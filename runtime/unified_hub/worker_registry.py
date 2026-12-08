"""Persistent worker registry and deterministic, non-executing CDEF scheduler."""
from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from guardian import ALLOWED_OPERATIONS

_WORKER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
MAX_WORKERS = 128
MAX_CAPABILITIES = 64
SUSPECT_AFTER_SECONDS = 90
OFFLINE_AFTER_SECONDS = 180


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
      heartbeat_at INTEGER NOT NULL,
      missed_heartbeats INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS cdef_schedules (
      run_id TEXT PRIMARY KEY,
      schedule_json TEXT NOT NULL,
      created_at INTEGER NOT NULL,
      FOREIGN KEY(run_id) REFERENCES cdef_runs(run_id)
    );
    """)
    columns = {row["name"] for row in con.execute("PRAGMA table_info(cdef_workers)").fetchall()}
    if "missed_heartbeats" not in columns:
        con.execute("ALTER TABLE cdef_workers ADD COLUMN missed_heartbeats INTEGER NOT NULL DEFAULT 0")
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
    normalized, seen = [], set()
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
            if operation.strip() not in ALLOWED_OPERATIONS:
                raise WorkerRegistryError(f"operation is not Guardian-allowlisted: {operation.strip()}")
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
    try:
        metadata_size = len(json.dumps(metadata, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise WorkerRegistryError("metadata must be strict JSON") from exc
    if not isinstance(metadata, dict) or metadata_size > 4096:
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
           metadata_json,registered_at,heartbeat_at,missed_heartbeats)
           VALUES(?,?,?,'ONLINE',?,?,?,0)
           ON CONFLICT(worker_id) DO UPDATE SET capabilities_json=excluded.capabilities_json,
           max_concurrency=excluded.max_concurrency,state='ONLINE',
           metadata_json=excluded.metadata_json,heartbeat_at=excluded.heartbeat_at,
           missed_heartbeats=0""",
        (worker["worker_id"], json.dumps(worker["capabilities"], sort_keys=True),
         worker["max_concurrency"], json.dumps(worker["metadata"], sort_keys=True),
         timestamp, timestamp),
    )
    con.commit()
    return {**worker, "state": "ONLINE", "heartbeat_at": timestamp, "missed_heartbeats": 0}


def heartbeat_worker(con: sqlite3.Connection, worker_id: str, timestamp: int) -> bool:
    # Apply the previous heartbeat's overdue transition before restoring liveness.
    # This prevents an offline worker from silently retaining approved work.
    sweep_workers(con, timestamp)
    cur = con.execute(
        """UPDATE cdef_workers SET heartbeat_at=?,state='ONLINE',missed_heartbeats=0
           WHERE worker_id=?""",
        (timestamp, worker_id),
    )
    con.commit()
    return cur.rowcount == 1


def sweep_workers(con: sqlite3.Connection, timestamp: int) -> dict[str, int]:
    """Advance liveness states and release leases held by OFFLINE workers."""
    counts = {"online": 0, "suspect": 0, "offline": 0, "leases_released": 0}
    rows = con.execute("SELECT worker_id,heartbeat_at FROM cdef_workers ORDER BY worker_id").fetchall()
    for row in rows:
        age = max(0, timestamp - row["heartbeat_at"])
        state = "OFFLINE" if age > OFFLINE_AFTER_SECONDS else (
            "SUSPECT" if age > SUSPECT_AFTER_SECONDS else "ONLINE"
        )
        con.execute("UPDATE cdef_workers SET state=?,missed_heartbeats=? WHERE worker_id=?",
                    (state, 1 if age > SUSPECT_AFTER_SECONDS else 0, row["worker_id"]))
        counts[state.lower()] += 1
        if state == "OFFLINE":
            table = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cdef_task_runtime'"
            ).fetchone()
            if table:
                cur = con.execute(
                    """UPDATE cdef_task_runtime SET status='awaiting_guardian',
                       assigned_worker=NULL,worker_id=NULL,lease_hash=NULL,lease_expires=NULL,
                       approval_actor=NULL,approval_reason=NULL,approval_worker=NULL,updated_at=?
                       WHERE assigned_worker=? AND status IN
                         ('leased','approved','awaiting_guardian','pending')""",
                    (timestamp, row["worker_id"]),
                )
                counts["leases_released"] += cur.rowcount
    con.commit()
    return counts


def list_workers(con: sqlite3.Connection, timestamp: int) -> list[dict[str, Any]]:
    sweep_workers(con, timestamp)
    rows = con.execute("SELECT * FROM cdef_workers ORDER BY worker_id").fetchall()
    return [{
        "worker_id": row["worker_id"],
        "capabilities": json.loads(row["capabilities_json"]),
        "max_concurrency": row["max_concurrency"],
        "state": row["state"],
        "heartbeat_at": row["heartbeat_at"],
        "heartbeat_age_seconds": max(0, timestamp - row["heartbeat_at"]),
        "missed_heartbeats": row["missed_heartbeats"],
        "metadata": json.loads(row["metadata_json"]),
    } for row in rows]


def find_capable(workers: list[dict[str, Any]], domain: str, operation: str,
                 capabilities: list[str] | None = None) -> list[dict[str, Any]]:
    """Return ONLINE workers matching domain, operation and optional capability labels."""
    matches = []
    for worker in workers:
        if worker.get("state") != "ONLINE":
            continue
        if any(cap.get("domain") == domain and operation in cap.get("operations", [])
               for cap in worker.get("capabilities", [])):
            advertised = {op for cap in worker.get("capabilities", [])
                          if cap.get("domain") == domain for op in cap.get("operations", [])}
            if capabilities and not set(capabilities).issubset(advertised):
                continue
            matches.append(worker)
    return sorted(matches, key=lambda item: item["worker_id"])


def build_schedule(request: dict[str, Any], workers: list[dict[str, Any]], timestamp: int) -> dict[str, Any]:
    """Create deterministic proposals only. It never dispatches or executes work."""
    eligible = [w for w in workers if w.get("state") == "ONLINE"
                and timestamp - w.get("heartbeat_at", 0) <= SUSPECT_AFTER_SECONDS]
    eligible.sort(key=lambda item: item["worker_id"])
    allocations = {worker["worker_id"]: 0 for worker in eligible}
    tasks = {task["task_id"]: task for task in request["request"]["tasks"]}
    assignments, task_states = [], {}
    for task_id in request["topological_order"]:
        task = tasks[task_id]
        dependencies = sorted(task["dependencies"])
        blocked_upstream = any(task_states.get(dep) in ("BLOCKED", "CANCELLED")
                               for dep in dependencies)
        if blocked_upstream:
            assignment = {"task_id": task_id, "worker_id": None, "state": "BLOCKED",
                           "reason": "UPSTREAM_BLOCKED", "dependencies": dependencies}
            assignments.append(assignment)
            task_states[task_id] = "BLOCKED"
            continue
        if task["operation"] not in ALLOWED_OPERATIONS:
            assignment = {"task_id": task_id, "worker_id": None, "state": "BLOCKED",
                          "reason": "OPERATION_NOT_ALLOWLISTED", "dependencies": dependencies}
            assignments.append(assignment)
            task_states[task_id] = "BLOCKED"
            continue
        candidates = []
        for worker in eligible:
            if allocations[worker["worker_id"]] >= worker["max_concurrency"]:
                continue
            if any(cap["domain"] == task["domain"] and task["operation"] in cap["operations"]
                   for cap in worker["capabilities"]):
                candidates.append(worker)
        if not candidates:
            assignment = {"task_id": task_id, "worker_id": None, "state": "PENDING",
                          "reason": "NO_CAPABLE_ONLINE_WORKER", "dependencies": dependencies}
            assignments.append(assignment)
            task_states[task_id] = "PENDING"
            continue
        chosen = min(candidates, key=lambda w: (allocations[w["worker_id"]], w["worker_id"]))
        allocations[chosen["worker_id"]] += 1
        state = "PENDING" if dependencies else "PENDING_GUARDIAN"
        assignments.append({"task_id": task_id, "worker_id": chosen["worker_id"],
                            "state": state, "dependencies": dependencies})
        task_states[task_id] = state
    blocked = sum(item["state"] == "BLOCKED" for item in assignments)
    pending = sum(item["state"] in ("PENDING", "PENDING_GUARDIAN") for item in assignments)
    return {
        "run_id": request["run_id"], "assignments": assignments,
        "status": "blocked" if blocked else ("pending" if pending else "ready"),
        "dispatch_enabled": False, "worker_contacted": False,
        "unschedulable_count": sum(
            item.get("reason") == "NO_CAPABLE_ONLINE_WORKER" for item in assignments
        ),
        "blocked_count": blocked,
    }
