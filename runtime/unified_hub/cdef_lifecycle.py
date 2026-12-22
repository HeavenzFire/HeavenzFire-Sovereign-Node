"""Guardian-gated CDEF task lifecycle.

This is a control-plane state machine. It issues bounded leases and accepts
structured outputs; it does not execute commands or contact worker processes.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from typing import Any

from guardian import latest_decision
from verification_service import VerificationError, verify_replay
from glyph_storage import GlyphRecordError, decode_record, encode_record

LEASE_SECONDS = 90
MAX_ATTEMPTS = 3
MAX_OUTPUT_BYTES = 65536


class LifecycleError(ValueError):
    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code = code
        self.status = status


def _canonical(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise LifecycleError("invalid_json", f"Value must be strict JSON: {exc}", 400) from exc


def ensure_lifecycle_tables(con: sqlite3.Connection) -> None:
    con.executescript("""
    CREATE TABLE IF NOT EXISTS cdef_task_runtime (
      run_id TEXT NOT NULL, task_id TEXT NOT NULL, status TEXT NOT NULL,
      assigned_worker TEXT, attempts INTEGER NOT NULL DEFAULT 0,
      max_attempts INTEGER NOT NULL DEFAULT 3,
      approval_actor TEXT, approval_reason TEXT, approval_worker TEXT,
      lease_hash TEXT, lease_expires INTEGER,
      idempotency_key TEXT, output_json TEXT, output_hash TEXT, provenance TEXT,
      worker_id TEXT, verified_by TEXT, verification_json TEXT,
      updated_at INTEGER NOT NULL,
      PRIMARY KEY(run_id, task_id),
      FOREIGN KEY(run_id) REFERENCES cdef_runs(run_id)
    );
    CREATE TABLE IF NOT EXISTS cdef_audit_events (
      id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
      task_id TEXT, at INTEGER NOT NULL, actor TEXT NOT NULL,
      event TEXT NOT NULL, details_json TEXT NOT NULL,
      previous_hash TEXT NOT NULL, event_hash TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS cdef_audit_glyphs (
      event_id INTEGER PRIMARY KEY,
      format_version TEXT NOT NULL,
      glyph_text TEXT NOT NULL,
      payload_sha256 TEXT NOT NULL,
      payload_bytes INTEGER NOT NULL,
      FOREIGN KEY(event_id) REFERENCES cdef_audit_events(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_cdef_runtime_run_status
      ON cdef_task_runtime(run_id, status);
    """)
    columns = {row["name"] for row in con.execute("PRAGMA table_info(cdef_task_runtime)").fetchall()}
    if "provenance" not in columns:
        con.execute("ALTER TABLE cdef_task_runtime ADD COLUMN provenance TEXT")
    if "approval_worker" not in columns:
        con.execute("ALTER TABLE cdef_task_runtime ADD COLUMN approval_worker TEXT")

    # Backfill valid pre-HFG audit rows. Invalid historical rows are left
    # untouched and will be reported as missing/unverified by the glyph API.
    legacy_rows = con.execute(
        """SELECT e.* FROM cdef_audit_events e
           LEFT JOIN cdef_audit_glyphs g ON g.event_id=e.id
           WHERE g.event_id IS NULL ORDER BY e.id"""
    ).fetchall()
    for row in legacy_rows:
        try:
            payload = {
                "run_id": row["run_id"], "task_id": row["task_id"],
                "at": row["at"], "actor": row["actor"], "event": row["event"],
                "details": json.loads(row["details_json"]),
                "previous_hash": row["previous_hash"],
            }
            encoded_payload = _canonical(payload).encode("utf-8")
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        digest = hashlib.sha256(encoded_payload).hexdigest()
        if not secrets.compare_digest(digest, row["event_hash"]):
            continue
        try:
            glyph_text = encode_record(encoded_payload)
        except GlyphRecordError:
            continue
        con.execute(
            """INSERT OR IGNORE INTO cdef_audit_glyphs
               (event_id,format_version,glyph_text,payload_sha256,payload_bytes)
               VALUES(?,?,?,?,?)""",
            (row["id"], "HFG-1", glyph_text, digest, len(encoded_payload)),
        )
    con.commit()


def audit(con: sqlite3.Connection, run_id: str, task_id: str | None,
          timestamp: int, actor: str, event: str, details: dict[str, Any]) -> None:
    previous = con.execute(
        "SELECT event_hash FROM cdef_audit_events WHERE run_id=? ORDER BY id DESC LIMIT 1",
        (run_id,)
    ).fetchone()
    previous_hash = previous["event_hash"] if previous else "0" * 64
    payload = {
        "run_id": run_id, "task_id": task_id, "at": timestamp,
        "actor": actor, "event": event, "details": details,
        "previous_hash": previous_hash,
    }
    digest = hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()
    canonical_payload = _canonical(payload).encode("utf-8")
    cursor = con.execute(
        """INSERT INTO cdef_audit_events(run_id,task_id,at,actor,event,
           details_json,previous_hash,event_hash) VALUES(?,?,?,?,?,?,?,?)""",
        (run_id, task_id, timestamp, actor, event, _canonical(details),
         previous_hash, digest),
    )
    # JSON remains canonical and authoritative; HFG-1 is a reversible,
    # checksummed second representation written in the same SQLite transaction.
    con.execute(
        """INSERT INTO cdef_audit_glyphs
           (event_id,format_version,glyph_text,payload_sha256,payload_bytes)
           VALUES(?,?,?,?,?)""",
        (cursor.lastrowid, "HFG-1", encode_record(canonical_payload),
         digest, len(canonical_payload)),
    )


def initialize_run(con: sqlite3.Connection, run_id: str, schedule: dict[str, Any],
                   timestamp: int) -> None:
    for item in schedule["assignments"]:
        initial_state = "blocked" if item["state"] == "BLOCKED" else "awaiting_guardian"
        con.execute(
            """INSERT INTO cdef_task_runtime
               (run_id,task_id,status,assigned_worker,updated_at)
               VALUES(?,?,?,?,?)
               ON CONFLICT(run_id,task_id) DO UPDATE SET
                 status=excluded.status, assigned_worker=excluded.assigned_worker,
                 approval_actor=NULL, approval_reason=NULL, approval_worker=NULL,
                 updated_at=excluded.updated_at
               WHERE (cdef_task_runtime.status IN
                 ('awaiting_guardian','pending','unschedulable','blocked')
                 OR (cdef_task_runtime.status='approved'
                     AND cdef_task_runtime.assigned_worker IS NOT excluded.assigned_worker))
                 AND cdef_task_runtime.lease_hash IS NULL""",
            (run_id, item["task_id"], initial_state, item.get("worker_id"), timestamp),
        )
    con.commit()


def _runtime(con: sqlite3.Connection, run_id: str, task_id: str):
    row = con.execute(
        "SELECT * FROM cdef_task_runtime WHERE run_id=? AND task_id=?",
        (run_id, task_id),
    ).fetchone()
    if not row:
        raise LifecycleError("task_not_initialized", "Task has no persisted schedule/runtime record", 404)
    return row


def authorize_task(con: sqlite3.Connection, run_id: str, task_id: str,
                   actor: str, reason: str, timestamp: int) -> dict[str, Any]:
    if not isinstance(actor, str) or not actor.strip() or len(actor) > 128:
        raise LifecycleError("invalid_guardian_actor", "actor is required (max 128 chars)", 400)
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
        raise LifecycleError("invalid_guardian_reason", "reason is required (max 1000 chars)", 400)
    con.execute("BEGIN IMMEDIATE")
    try:
        row = _runtime(con, run_id, task_id)
        decision = latest_decision(con, run_id, task_id)
        if (not decision or not decision["allowed"]
                or decision.get("worker_id") != row["assigned_worker"]):
            reason_code = decision["reason"] if decision else "GUARDIAN_DECISION_MISSING"
            if decision and decision.get("worker_id") != row["assigned_worker"]:
                reason_code = "GUARDIAN_WORKER_BINDING_MISMATCH"
            raise LifecycleError("guardian_denied", reason_code, 403)
        if row["status"] not in ("awaiting_guardian", "pending", "approved"):
            raise LifecycleError("task_not_approvable", f"Task state is {row['status']}")
        if not row["assigned_worker"]:
            raise LifecycleError("worker_assignment_missing", "Task has no capable worker assignment")
        con.execute(
            """UPDATE cdef_task_runtime SET status='approved',approval_actor=?,
               approval_reason=?,approval_worker=?,updated_at=? WHERE run_id=? AND task_id=?""",
            (actor.strip(), reason.strip(), row["assigned_worker"], timestamp, run_id, task_id),
        )
        audit(con, run_id, task_id, timestamp, actor.strip(), "guardian_approved",
              {"reason": reason.strip(), "worker_id": row["assigned_worker"]})
        con.commit()
        return {"run_id": run_id, "task_id": task_id, "status": "approved",
                "approval_actor": actor.strip(), "approval_worker": row["assigned_worker"]}
    except Exception:
        con.rollback()
        raise


def _expire_lease(con: sqlite3.Connection, row: sqlite3.Row,
                  timestamp: int) -> sqlite3.Row:
    if row["status"] != "leased" or not row["lease_expires"] or row["lease_expires"] > timestamp:
        return row
    attempts = row["attempts"]
    next_state = "failed" if attempts >= row["max_attempts"] else "approved"
    con.execute(
        """UPDATE cdef_task_runtime SET status=?,lease_hash=NULL,lease_expires=NULL,
           updated_at=? WHERE run_id=? AND task_id=?""",
        (next_state, timestamp, row["run_id"], row["task_id"]),
    )
    audit(con, row["run_id"], row["task_id"], timestamp, "system",
          "lease_expired", {"attempts": attempts, "next_state": next_state})
    con.commit()
    return _runtime(con, row["run_id"], row["task_id"])


def claim_task(con: sqlite3.Connection, run_id: str, task_id: str,
               worker_id: str, timestamp: int) -> dict[str, Any]:
    if not isinstance(worker_id, str) or not worker_id.strip():
        raise LifecycleError("invalid_worker", "worker_id is required", 400)
    _expire_lease(con, _runtime(con, run_id, task_id), timestamp)
    con.execute("BEGIN IMMEDIATE")
    try:
        # Re-read under the write lock so two claimants cannot race a task or
        # oversubscribe a worker across multiple runs.
        row = _runtime(con, run_id, task_id)
        if row["attempts"] >= row["max_attempts"] and row["status"] == "failed":
            raise LifecycleError("attempt_limit_reached", "Task exhausted its retry budget")
        if row["status"] != "approved":
            raise LifecycleError("task_not_claimable", f"Task state is {row['status']}")
        if row["assigned_worker"] != worker_id:
            raise LifecycleError("worker_not_assigned", "Worker is not assigned to this task", 403)
        policy = latest_decision(con, run_id, task_id)
        if not policy:
            raise LifecycleError("guardian_denied", "GUARDIAN_DECISION_MISSING", 403)
        if not policy["allowed"]:
            raise LifecycleError("guardian_denied", policy["reason"], 403)
        if policy.get("worker_id") != worker_id:
            raise LifecycleError("guardian_denied", "GUARDIAN_WORKER_BINDING_MISMATCH", 403)
        if row["approval_worker"] != worker_id:
            raise LifecycleError("approval_worker_mismatch",
                                 "Guardian approval is not bound to this worker assignment", 403)
        registered = con.execute(
            "SELECT state,heartbeat_at,capabilities_json,max_concurrency "
            "FROM cdef_workers WHERE worker_id=?", (worker_id,)
        ).fetchone()
        if (not registered or registered["state"] != "ONLINE"
                or timestamp - registered["heartbeat_at"] > 90):
            raise LifecycleError("worker_not_live", "Worker is not registered with a fresh heartbeat", 403)
        run = con.execute("SELECT request_json FROM cdef_runs WHERE run_id=?", (run_id,)).fetchone()
        if not run:
            raise LifecycleError("cdef_run_not_found", "CDEF run does not exist", 404)
        request = json.loads(run["request_json"])
        task = next((t for t in request["tasks"] if t["task_id"] == task_id), None)
        if task is None:
            raise LifecycleError("task_not_found", "Task is not part of this run", 404)
        capabilities = json.loads(registered["capabilities_json"])
        if not any(cap.get("domain") == task["domain"]
                   and task["operation"] in cap.get("operations", [])
                   for cap in capabilities):
            raise LifecycleError("worker_capability_changed",
                                 "Worker no longer advertises this task capability", 403)
        for dependency in task["dependencies"]:
            dep = _runtime(con, run_id, dependency)
            if dep["status"] != "completed":
                raise LifecycleError("dependencies_incomplete",
                                     f"Dependency {dependency} is {dep['status']}")
        if row["attempts"] >= row["max_attempts"]:
            raise LifecycleError("attempt_limit_reached", "Task exhausted its retry budget")
        active_leases = con.execute(
            """SELECT COUNT(*) AS active FROM cdef_task_runtime
               WHERE assigned_worker=? AND status='leased' AND lease_expires>?""",
            (worker_id, timestamp),
        ).fetchone()["active"]
        if active_leases >= registered["max_concurrency"]:
            raise LifecycleError("worker_capacity_exhausted",
                                 "Worker has reached its global active-lease limit")
        token = secrets.token_urlsafe(32)
        expires = timestamp + LEASE_SECONDS
        attempts = row["attempts"] + 1
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        changed = con.execute(
            """UPDATE cdef_task_runtime SET status='leased',attempts=?,lease_hash=?,
               lease_expires=?,worker_id=?,updated_at=?
               WHERE run_id=? AND task_id=? AND status='approved' AND attempts=?""",
            (attempts, token_hash, expires, worker_id, timestamp,
             run_id, task_id, row["attempts"]),
        )
        if changed.rowcount != 1:
            raise LifecycleError("claim_race", "Task was claimed concurrently; refresh runtime state")
        audit(con, run_id, task_id, timestamp, worker_id, "lease_issued",
              {"attempt": attempts, "lease_expires": expires,
               "worker_active_leases": active_leases + 1})
        con.commit()
        return {"run_id": run_id, "task_id": task_id, "worker_id": worker_id,
                "status": "leased", "lease_token": token, "lease_expires": expires,
                "attempt": attempts, "execution_enabled": False,
                "note": "Lease authorizes structured result submission only; it does not execute code."}
    except Exception:
        con.rollback()
        raise

def complete_task(con: sqlite3.Connection, run_id: str, task_id: str,
                  worker_id: str, lease_token: str, idempotency_key: str,
                  output: Any, output_hash: str, provenance: str,
                  timestamp: int) -> dict[str, Any]:
    if provenance not in ("emulated", "simulated", "analytical", "measured"):
        raise LifecycleError("invalid_provenance", "provenance must be emulated, simulated, analytical, or measured", 400)
    if not isinstance(output_hash, str) or len(output_hash) != 64:
        raise LifecycleError("output_hash_required", "outputHash must be a 64-character SHA-256 digest", 400)
    if not isinstance(output, dict):
        raise LifecycleError("invalid_output", "output must be a JSON object", 400)
    encoded = _canonical(output)
    if provenance == "measured":
        measurement = output.get("measurement")
        if (not isinstance(measurement, dict) or measurement.get("measured") is not True
                or isinstance(measurement.get("value"), bool)
                or not isinstance(measurement.get("value"), (int, float))
                or measurement.get("value") < 0
                or not isinstance(measurement.get("unit"), str)
                or not measurement.get("unit", "").strip()):
            raise LifecycleError("measurement_evidence_required",
                                 "measured provenance requires a measured value and unit", 400)
    if len(encoded.encode("utf-8")) > MAX_OUTPUT_BYTES:
        raise LifecycleError("output_too_large", f"output exceeds {MAX_OUTPUT_BYTES} bytes", 413)
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 128:
        raise LifecycleError("invalid_idempotency_key", "idempotency_key is required (max 128 chars)", 400)
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    if not secrets.compare_digest(output_hash.lower(), digest):
        raise LifecycleError("output_hash_mismatch", "outputHash does not match canonical output", 400)
    if not isinstance(lease_token, str) or not lease_token:
        raise LifecycleError("invalid_lease", "Lease token is required", 403)

    con.execute("BEGIN IMMEDIATE")
    try:
        row = _runtime(con, run_id, task_id)
        if row["status"] == "awaiting_verification" and row["idempotency_key"] == idempotency_key:
            if (not secrets.compare_digest(row["output_hash"] or "", digest)
                    or row["provenance"] != provenance):
                raise LifecycleError("idempotency_conflict",
                                     "Idempotency key was already used with different output or provenance", 409)
            con.commit()
            return {"run_id": run_id, "task_id": task_id, "status": row["status"],
                    "output_hash": row["output_hash"], "idempotent_replay": True}
        if row["status"] != "leased":
            raise LifecycleError("task_not_leased", f"Task state is {row['status']}")
        if not row["lease_expires"] or row["lease_expires"] <= timestamp:
            _expire_lease(con, row, timestamp)
            raise LifecycleError("lease_expired", "Lease expired before completion")
        token_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        if row["worker_id"] != worker_id or not secrets.compare_digest(row["lease_hash"] or "", token_hash):
            raise LifecycleError("invalid_lease", "Worker or lease token does not match", 403)
        changed = con.execute(
            """UPDATE cdef_task_runtime SET status='awaiting_verification',
               idempotency_key=?,output_json=?,output_hash=?,provenance=?,lease_hash=NULL,
               lease_expires=NULL,updated_at=? WHERE run_id=? AND task_id=? AND status='leased'""",
            (idempotency_key, encoded, digest, provenance, timestamp, run_id, task_id),
        )
        if changed.rowcount != 1:
            raise LifecycleError("completion_race", "Task state changed before result submission")
        audit(con, run_id, task_id, timestamp, worker_id, "output_submitted",
              {"idempotency_key": idempotency_key, "output_hash": digest,
               "provenance": provenance})
        con.commit()
        return {"run_id": run_id, "task_id": task_id, "status": "awaiting_verification",
                "output_hash": digest, "idempotent_replay": False}
    except Exception:
        con.rollback()
        raise


def cascade_terminal_dependencies(con: sqlite3.Connection, run_id: str,
                                    timestamp: int) -> int:
    """Block unstarted descendants when a prerequisite fails or is cancelled."""
    run = con.execute("SELECT request_json FROM cdef_runs WHERE run_id=?", (run_id,)).fetchone()
    if not run:
        return 0
    tasks = json.loads(run["request_json"]).get("tasks", [])
    terminal = {"failed", "cancelled", "blocked", "unschedulable"}
    eligible = {"awaiting_guardian", "pending", "approved", "unschedulable"}
    changed = 0
    for _ in range(len(tasks)):
        rows = {
            row["task_id"]: row
            for row in con.execute(
                "SELECT task_id,status FROM cdef_task_runtime WHERE run_id=?", (run_id,)
            ).fetchall()
        }
        pass_changed = False
        for task in tasks:
            row = rows.get(task["task_id"])
            if not row or row["status"] not in eligible:
                continue
            blocked_by = [
                dep for dep in task.get("dependencies", [])
                if dep in rows and rows[dep]["status"] in terminal
            ]
            if not blocked_by:
                continue
            con.execute(
                """UPDATE cdef_task_runtime SET status='blocked',assigned_worker=NULL,
                   worker_id=NULL,lease_hash=NULL,lease_expires=NULL,
                   approval_actor=NULL,approval_reason=NULL,approval_worker=NULL,updated_at=?
                   WHERE run_id=? AND task_id=?""",
                (timestamp, run_id, task["task_id"]),
            )
            audit(con, run_id, task["task_id"], timestamp, "system:dependency-cascade",
                  "dependency_blocked", {"blocked_by": sorted(blocked_by)})
            changed += 1
            pass_changed = True
        if not pass_changed:
            break
    return changed


def verify_task(con: sqlite3.Connection, run_id: str, task_id: str,
                verifier_id: str, replay_input_hash: str,
                replay_output: dict[str, Any], timestamp: int) -> dict[str, Any]:
    if not isinstance(verifier_id, str) or not verifier_id.strip():
        raise LifecycleError("invalid_verifier", "verifier_id is required", 400)
    if not isinstance(replay_output, dict):
        raise LifecycleError("invalid_replay_output", "replay_output must be a JSON object", 400)
    con.execute("BEGIN IMMEDIATE")
    try:
        row = _runtime(con, run_id, task_id)
        if row["status"] != "awaiting_verification":
            raise LifecycleError("task_not_verifiable", f"Task state is {row['status']}")
        verifier_id = verifier_id.strip()
        if verifier_id == row["worker_id"]:
            raise LifecycleError("independent_verifier_required",
                                 "Verifier must differ from executing worker", 403)
        run = con.execute("SELECT request_json FROM cdef_runs WHERE run_id=?", (run_id,)).fetchone()
        if not run:
            raise LifecycleError("cdef_run_not_found", "CDEF run does not exist", 404)
        request = json.loads(run["request_json"])
        task = next((item for item in request.get("tasks", [])
                     if item.get("task_id") == task_id), None)
        if task is None:
            raise LifecycleError("task_not_found", "Task is not part of this run", 404)
        verifier = con.execute(
            "SELECT state,heartbeat_at,capabilities_json FROM cdef_workers WHERE worker_id=?",
            (verifier_id,),
        ).fetchone()
        if not verifier or verifier["state"] != "ONLINE" or timestamp - verifier["heartbeat_at"] > 90:
            raise LifecycleError("verifier_not_live", "Verifier must be registered with a fresh heartbeat", 403)
        verifier_caps = json.loads(verifier["capabilities_json"])
        has_verify = any(cap.get("domain") == "verification" and "verify" in cap.get("operations", [])
                         for cap in verifier_caps)
        has_replay = any(cap.get("domain") == task["domain"]
                         and task["operation"] in cap.get("operations", [])
                         for cap in verifier_caps)
        if not has_verify or not has_replay:
            raise LifecycleError(
                "verifier_capability_required",
                "Verifier must advertise verification.verify and the task's exact domain/operation capability",
                403,
            )
        try:
            checked = verify_replay(
                task, row["output_json"], row["output_hash"],
                replay_input_hash, replay_output,
            )
        except VerificationError as exc:
            raise LifecycleError(exc.code.lower(), str(exc), 400) from exc

        final_state = "completed" if checked["decision"] == "pass" else "failed"
        evidence_json = _canonical({
            **checked["evidence"],
            "verifier_id": verifier_id,
            "verification_timestamp": timestamp,
        })
        changed = con.execute(
            """UPDATE cdef_task_runtime SET status=?,verified_by=?,verification_json=?,
               updated_at=? WHERE run_id=? AND task_id=? AND status='awaiting_verification'""",
            (final_state, verifier_id, evidence_json, timestamp, run_id, task_id),
        )
        if changed.rowcount != 1:
            raise LifecycleError("verification_race", "Task state changed during verification")
        audit(con, run_id, task_id, timestamp, verifier_id, "independent_replay_verification",
              {"decision": checked["decision"], "output_hash": row["output_hash"],
               "replay_output_hash": checked["replay_output_sha256"],
               "input_fingerprint_sha256": checked["input_fingerprint_sha256"],
               "evidence": checked["evidence"]})
        if final_state == "failed":
            cascade_terminal_dependencies(con, run_id, timestamp)
        con.commit()
        return {
            "run_id": run_id, "task_id": task_id, "status": final_state,
            "verified_by": verifier_id, "output_hash": row["output_hash"],
            "replay_output_hash": checked["replay_output_sha256"],
            "input_fingerprint_sha256": checked["input_fingerprint_sha256"],
            "match": checked["match"], "verification_method": "independent_replay_sha256",
        }
    except Exception:
        con.rollback()
        raise


def cancel_task(con: sqlite3.Connection, run_id: str, task_id: str,
                actor: str, reason: str, timestamp: int) -> dict[str, Any]:
    if not isinstance(actor, str) or not actor.strip() or not isinstance(reason, str) or not reason.strip():
        raise LifecycleError("cancellation_reason_required", "actor and reason are required", 400)
    con.execute("BEGIN IMMEDIATE")
    try:
        row = _runtime(con, run_id, task_id)
        if row["status"] in ("completed", "failed", "cancelled", "blocked", "unschedulable"):
            raise LifecycleError("task_terminal", f"Task state is {row['status']}")
        changed = con.execute(
            """UPDATE cdef_task_runtime SET status='cancelled',lease_hash=NULL,
               lease_expires=NULL,approval_actor=NULL,approval_reason=NULL,
               approval_worker=NULL,updated_at=?
               WHERE run_id=? AND task_id=? AND status=?""",
            (timestamp, run_id, task_id, row["status"]),
        )
        if changed.rowcount != 1:
            raise LifecycleError("cancellation_race", "Task state changed before cancellation")
        audit(con, run_id, task_id, timestamp, actor.strip(), "task_cancelled",
              {"reason": reason.strip()[:1000]})
        cascade_terminal_dependencies(con, run_id, timestamp)
        con.commit()
        return {"run_id": run_id, "task_id": task_id, "status": "cancelled"}
    except Exception:
        con.rollback()
        raise


def audit_head(con: sqlite3.Connection, run_id: str) -> str:
    """Return the current chain head for storage in an independent trusted system."""
    row = con.execute(
        "SELECT event_hash FROM cdef_audit_events WHERE run_id=? ORDER BY id DESC LIMIT 1",
        (run_id,),
    ).fetchone()
    return row["event_hash"] if row else "0" * 64


def verify_audit_chain(con: sqlite3.Connection, run_id: str,
                       expected_head: str | None = None) -> bool:
    """Verify links and, when supplied, compare with an externally stored chain head."""
    rows = con.execute(
        "SELECT * FROM cdef_audit_events WHERE run_id=? ORDER BY id", (run_id,)
    ).fetchall()
    previous_hash = "0" * 64
    for row in rows:
        try:
            details = json.loads(row["details_json"])
        except (TypeError, json.JSONDecodeError):
            return False
        payload = {
            "run_id": row["run_id"], "task_id": row["task_id"], "at": row["at"],
            "actor": row["actor"], "event": row["event"], "details": details,
            "previous_hash": previous_hash,
        }
        if row["previous_hash"] != previous_hash:
            return False
        try:
            digest = hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()
        except LifecycleError:
            return False
        if not secrets.compare_digest(digest, row["event_hash"]):
            return False
        previous_hash = row["event_hash"]
    if expected_head is not None:
        if (not isinstance(expected_head, str)
                or len(expected_head) != 64
                or not secrets.compare_digest(previous_hash, expected_head)):
            return False
    return True


def glyph_records(con: sqlite3.Connection, run_id: str) -> list[dict[str, Any]]:
    """Return glyph sidecars and verify they decode to their audit event hash."""
    rows = con.execute(
        """SELECT g.event_id,g.format_version,g.glyph_text,g.payload_sha256,
                  g.payload_bytes,e.event_hash,e.event
           FROM cdef_audit_glyphs g
           JOIN cdef_audit_events e ON e.id=g.event_id
           WHERE e.run_id=? ORDER BY g.event_id""",
        (run_id,),
    ).fetchall()
    records = []
    for row in rows:
        try:
            payload = decode_record(row["glyph_text"])
            decoded_hash = hashlib.sha256(payload).hexdigest()
            verified = (
                row["format_version"] == "HFG-1"
                and len(payload) == row["payload_bytes"]
                and secrets.compare_digest(decoded_hash, row["payload_sha256"])
                and secrets.compare_digest(decoded_hash, row["event_hash"])
            )
        except (GlyphRecordError, TypeError):
            verified = False
        records.append({
            "event_id": row["event_id"],
            "event": row["event"],
            "format_version": row["format_version"],
            "glyph_text": row["glyph_text"],
            "payload_sha256": row["payload_sha256"],
            "payload_bytes": row["payload_bytes"],
            "integrity_verified": verified,
        })
    return records


def runtime_snapshot(con: sqlite3.Connection, run_id: str) -> dict[str, Any]:
    rows = con.execute(
        "SELECT * FROM cdef_task_runtime WHERE run_id=? ORDER BY task_id", (run_id,)
    ).fetchall()
    events = con.execute(
        "SELECT id,task_id,at,actor,event,details_json,previous_hash,event_hash "
        "FROM cdef_audit_events WHERE run_id=? ORDER BY id", (run_id,)
    ).fetchall()
    audit_events = []
    for event_row in events:
        try:
            details = json.loads(event_row["details_json"])
            details_invalid = False
        except (TypeError, json.JSONDecodeError):
            details = None
            details_invalid = True
        audit_events.append({
            "id": event_row["id"], "task_id": event_row["task_id"],
            "at": event_row["at"], "actor": event_row["actor"],
            "event": event_row["event"], "details": details,
            "details_invalid": details_invalid,
            "details_raw": event_row["details_json"] if details_invalid else None,
            "previous_hash": event_row["previous_hash"],
            "event_hash": event_row["event_hash"],
        })
    return {
        "run_id": run_id,
        "audit_chain_valid": verify_audit_chain(con, run_id),
        "tasks": [{
            "task_id": r["task_id"], "status": r["status"],
            "assigned_worker": r["assigned_worker"], "attempts": r["attempts"],
            "max_attempts": r["max_attempts"], "approval_actor": r["approval_actor"],
            "approval_worker": r["approval_worker"], "lease_expires": r["lease_expires"],
            "output_hash": r["output_hash"], "provenance": r["provenance"],
            "verified_by": r["verified_by"],
        } for r in rows],
        "audit_events": audit_events,
    }
