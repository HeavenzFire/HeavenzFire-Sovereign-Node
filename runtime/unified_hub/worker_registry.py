"""Bounded worker registry and deterministic, non-executing CDEF planner.

Workers advertise explicit domain/operation capabilities. Scheduling produces
persisted assignments only; it never contacts a worker or starts a process.
"""
from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

_WORKER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
MAX_WORKERS = 128
MAX_CAPABILITIES = 64
HEARTBEAT_TTL_SECONDS = 90


class WorkerRegistryError(ValueError):
    pass


def ensure_worker_tables(con: sqlite3.Connection) -> None:
    con.executescript("""
    CREATE TABLE IF NOT EXISTS cdef_workers (
      worker_id TEXT PRIMARY KEY,
      capabilities_json TEXT NOT NULL,
      max_concurrency INTEGER NOT NULL,
      state TEXT NOT NULL,
      metadata_json TEXT NOT NULL,
      registered_at INTEGER NOT NULL,
      heartbeat_at INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS cdef_schedules (
      run_id TEXT PRIMARY KEY,
      schedule_json TEXT NOT NULL,
      created_at INTEGER NOT NULL,
      FOREIGN KEY(run_id) REFERENCES cdef_runs(run_id)
    );
    """)
    con.commit()


def validate_worker(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise WorkerRegistryError("worker registration must be an object")
    worker_id = payload.get("worker_id")
    if not isinstance(worker_id, str) or not _WORKER_ID.fullmatch(worker_id):
        raise WorkerRegistryError("worker_id must be a 1..128 character identifier")
    capabilities = payload.get("capabilities")
    if not isinstance(capabilities, list) or not capabilities or len(capabilities) > MAX_CAPABILITIES:
        raise WorkerRegistryError(f"capabilities must contain 1..{MAX_CAPABILITIES} entries")
    normalized = []
    seen = set()
    for item in capabilities:
        if not isinstance(item, dict):
            raise WorkerRegistryError("each capability must be an object")
        domain, operations = item.get("domain"), item.get("operations")
        if not isinstance(domain, str) or not domain.strip() or len(domain) > 128:
            raise WorkerRegistryError("capability domain must be a non-empty string")
        if not isinstance(operations, list) or not operations or len(operations) > 64:
            raise WorkerRegistryError("capability operations must contain 1..64 entries")
        clean_ops = []
        for operation in operations:
            if not isinstance(operation, str) or not operation.strip() or len(operation) > 128:
                raise WorkerRegistryError("operation names must be non-empty strings")
            clean_ops.append(operation.strip())
        key = (domain.strip(), tuple(sorted(set(clean_ops))))
        if key in seen:
            raise WorkerRegistryError("duplicate capability entry")
        seen.add(key)
        normalized.append({"domain": domain.strip(), "operations": sorted(set(clean_ops))})
    capacity = payload.get("max_concurrency", 1)
    if isinstance(capacity, bool) or not isinstance(capacity, int) or not 1 <= capacity <= 64:
        raise WorkerRegistryError("max_concurrency must be an integer from 1 to 64")
    metadata = payload.get("metadata", {})
    if not isinstance(metadata, dict) or len(json.dumps(metadata, ensure_ascii=False)) > 4096:
        raise WorkerRegistryError("metadata must be an object no larger than 4096 characters")
    return {
        "worker_id": worker_id,
        "capabilities": sorted(normalized, key=lambda x: (x["domain"], x["operations"][0])),
        "max_concurrency": capacity,
        "metadata": metadata,
    }


def register_worker(con: sqlite3.Connection, payload: Any, timestamp: int) -> dict[str, Any]:
    worker = validate_worker(payload)
    con.execute(
        """INSERT INTO cdef_workers(worker_id,capabilities_json,max_concurrency,state,
           metadata_json,registered_at,heartbeat_at) VALUES(?,?,?,'active',?,?,?)
           ON CONFLICT(worker_id) DO UPDATE SET capabilities_json=excluded.capabilities_json,
           max_concurrency=excluded.max_concurrency,state='active',
           metadata_json=excluded.metadata_json,heartbeat_at=excluded.heartbeat_at""",
        (worker["worker_id"], json.dumps(worker["capabilities"], sort_keys=True),
         worker["max_concurrency"], json.dumps(worker["metadata"], sort_keys=True),
         timestamp, timestamp),
    )
    con.commit()
    return {**worker, "state": "active", "heartbeat_at": timestamp}


def heartbeat_worker(con: sqlite3.Connection, worker_id: str, timestamp: int) -> bool:
    cur = con.execute(
        "UPDATE cdef_workers SET heartbeat_at=? WHERE worker_id=? AND state='active'",
        (timestamp, worker_id),
    )
    con.commit()
    return cur.rowcount == 1


def list_workers(con: sqlite3.Connection, timestamp: int) -> list[dict[str, Any]]:
    rows = con.execute("SELECT * FROM cdef_workers ORDER BY worker_id").fetchall()
    result = []
    for row in rows:
        age = max(0, timestamp - row["heartbeat_at"])
        result.append({
            "worker_id": row["worker_id"],
            "capabilities": json.loads(row["capabilities_json"]),
            "max_concurrency": row["max_concurrency"],
            "state": "stale" if age > HEARTBEAT_TTL_SECONDS else row["state"],
            "heartbeat_at": row["heartbeat_at"],
            "heartbeat_age_seconds": age,
            "metadata": json.loads(row["metadata_json"]),
        })
    return result


def build_schedule(request: dict[str, Any], workers: list[dict[str, Any]], timestamp: int) -> dict[str, Any]:
    """Create a deterministic assignment proposal; no dispatch or reservation occurs."""
    eligible = []
    for worker in workers:
        if worker.get("state") != "active":
            continue
        if timestamp - worker.get("heartbeat_at", 0) > HEARTBEAT_TTL_SECONDS:
            continue
        eligible.append(worker)
    eligible.sort(key=lambda item: item["worker_id"])
    allocations = {worker["worker_id"]: 0 for worker in eligible}
    assignments = []
    for task_id in request["topological_order"]:
        task = next(task for task in request["request"]["tasks"] if task["task_id"] == task_id)
        candidates = []
        for worker in eligible:
            if allocations[worker["worker_id"]] >= worker["max_concurrency"]:
                continue
            if any(cap["domain"] == task["domain"] and task["operation"] in cap["operations"]
                   for cap in worker["capabilities"]):
                candidates.append(worker)
        if not candidates:
            assignments.append({
                "task_id": task_id, "worker_id": None, "state": "unschedulable",
                "dependencies": task["dependencies"],
            })
            continue
        chosen = min(candidates, key=lambda w: (allocations[w["worker_id"]], w["worker_id"]))
        allocations[chosen["worker_id"]] += 1
        assignments.append({
            "task_id": task_id, "worker_id": chosen["worker_id"],
            "state": "ready" if not task["dependencies"] else "blocked_on_dependencies",
            "dependencies": task["dependencies"],
        })
    unschedulable = sum(item["state"] == "unschedulable" for item in assignments)
    return {
        "run_id": request["run_id"],
        "assignments": assignments,
        "status": "schedulable" if unschedulable == 0 else "partially_schedulable",
        "dispatch_enabled": False,
        "worker_contacted": False,
        "unschedulable_count": unschedulable,
    }
