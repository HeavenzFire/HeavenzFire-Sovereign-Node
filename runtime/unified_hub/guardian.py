"""Fail-closed Guardian policy for CDEF scheduling decisions."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

ALLOWED_OPERATIONS = frozenset({
    "bell-ghz", "laplace-div", "hfwbc-compress", "gyroid-3d",
    "vortex-loop", "grant-exact", "provenance-hash", "pixel-render",
    "verify", "inference.chat",
})


def ensure_guardian_tables(con: sqlite3.Connection) -> None:
    con.execute("""
      CREATE TABLE IF NOT EXISTS cdef_guardian_decisions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        plan_id TEXT NOT NULL,
        task_id TEXT NOT NULL,
        worker_id TEXT,
        allowed INTEGER NOT NULL,
        reason TEXT NOT NULL,
        timestamp INTEGER NOT NULL
      )
    """)
    columns = {row["name"] for row in con.execute("PRAGMA table_info(cdef_guardian_decisions)").fetchall()}
    if "worker_id" not in columns:
        con.execute("ALTER TABLE cdef_guardian_decisions ADD COLUMN worker_id TEXT")
    con.execute("CREATE INDEX IF NOT EXISTS idx_guardian_plan_task ON cdef_guardian_decisions(plan_id, task_id, id)")
    con.commit()


def evaluate_task(task: Any, worker: dict[str, Any] | None) -> tuple[bool, str]:
    """Return a fail-closed policy decision. This function never executes inputs."""
    if not isinstance(task, dict):
        return False, "INVALID_CONTRACT"
    for field in ("task_id", "domain", "operation"):
        value = task.get(field)
        if not isinstance(value, str) or not value.strip():
            return False, "INVALID_CONTRACT"
    operation = task["operation"].strip()
    if operation not in ALLOWED_OPERATIONS:
        return False, "OPERATION_NOT_ALLOWLISTED"
    inputs = task.get("inputs") if isinstance(task.get("inputs"), dict) else {}
    energy_claimed = bool(task.get("energy_claimed") or inputs.get("energy_claimed"))
    if energy_claimed:
        measurement = task.get("energy_measurement") or inputs.get("energy_measurement")
        if not isinstance(measurement, dict) or measurement.get("measured") is not True:
            return False, "ENERGY_CLAIM_WITHOUT_MEASUREMENT"
        value = measurement.get("value")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            return False, "INVALID_ENERGY_MEASUREMENT"
        if not isinstance(measurement.get("unit"), str) or not measurement["unit"].strip():
            return False, "INVALID_ENERGY_MEASUREMENT"
    if task.get("exec_as_command") is True or inputs.get("exec_as_command") is True:
        return False, "MODEL_OUTPUT_CANNOT_BE_COMMAND"
    if (not isinstance(worker, dict) or not isinstance(worker.get("worker_id"), str)
            or worker.get("state") != "ONLINE"):
        return False, "UNKNOWN_WORKER"
    if operation == "inference.chat":
        model = task.get("model") or inputs.get("model")
        if not isinstance(model, str) or not model.strip():
            return False, "INFERENCE_MODEL_REQUIRED"
    return True, "GUARDIAN_APPROVED"


def record_decision(con: sqlite3.Connection, plan_id: str, task: Any,
                    worker: dict[str, Any] | None, timestamp: int) -> dict[str, Any]:
    task_id = task.get("task_id") if isinstance(task, dict) else None
    allowed, reason = evaluate_task(task, worker)
    con.execute(
        "INSERT INTO cdef_guardian_decisions(plan_id,task_id,worker_id,allowed,reason,timestamp) VALUES(?,?,?,?,?,?)",
        (plan_id, task_id or "", worker.get("worker_id") if isinstance(worker, dict) else None,
         1 if allowed else 0, reason, timestamp),
    )
    con.commit()
    return {"plan_id": plan_id, "task_id": task_id, "allowed": allowed,
            "reason": reason, "timestamp": timestamp}


def latest_decision(con: sqlite3.Connection, plan_id: str, task_id: str) -> dict[str, Any] | None:
    row = con.execute(
        """SELECT plan_id,task_id,worker_id,allowed,reason,timestamp
           FROM cdef_guardian_decisions WHERE plan_id=? AND task_id=?
           ORDER BY id DESC LIMIT 1""",
        (plan_id, task_id),
    ).fetchone()
    if not row:
        return None
    return {"plan_id": row["plan_id"], "task_id": row["task_id"],
            "worker_id": row["worker_id"], "allowed": bool(row["allowed"]),
            "reason": row["reason"], "timestamp": row["timestamp"]}
