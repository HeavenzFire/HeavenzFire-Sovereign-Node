"""Lifecycle state-machine tests; no worker process is launched."""
import hashlib
import json
import sqlite3
import unittest

from cdef_lifecycle import (
    LifecycleError, authorize_task, claim_task, complete_task, cancel_task,
    ensure_lifecycle_tables, initialize_run, runtime_snapshot, verify_task, verify_audit_chain, audit_head,
)
from guardian import ensure_guardian_tables, record_decision
from verification_service import task_input_fingerprint


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        self.con.execute("CREATE TABLE cdef_runs(run_id TEXT PRIMARY KEY, request_json TEXT NOT NULL)")
        self.request = {
            "tasks": [
                {"task_id": "prepare", "domain": "quantum", "operation": "bell-ghz", "inputs": {}, "dependencies": []},
                {"task_id": "verify", "domain": "verification", "operation": "verify", "inputs": {}, "dependencies": ["prepare"]},
            ]
        }
        self.con.execute("INSERT INTO cdef_runs VALUES(?,?)",
                         ("run-1", json.dumps(self.request)))
        self.con.execute("""CREATE TABLE cdef_workers(
            worker_id TEXT PRIMARY KEY, state TEXT NOT NULL, heartbeat_at INTEGER NOT NULL,
            capabilities_json TEXT NOT NULL, max_concurrency INTEGER NOT NULL)""")
        self.con.executemany("INSERT INTO cdef_workers VALUES(?,?,?,?,?)", [
            ("worker-a", "ONLINE", 100, json.dumps([{"domain": "quantum", "operations": ["bell-ghz"]}]), 2),
            ("worker-b", "ONLINE", 100, json.dumps([{"domain": "verification", "operations": ["verify"]}]), 2),
            ("worker-c", "ONLINE", 100, json.dumps([{"domain": "classical", "operations": ["analyze"]}]), 2),
        ])
        ensure_guardian_tables(self.con)
        ensure_lifecycle_tables(self.con)
        record_decision(self.con, "run-1", self.request["tasks"][0], {"worker_id": "worker-a", "state": "ONLINE"}, 100)
        record_decision(self.con, "run-1", self.request["tasks"][1], {"worker_id": "worker-b", "state": "ONLINE"}, 100)
        schedule = {"assignments": [
            {"task_id": "prepare", "worker_id": "worker-a", "state": "READY"},
            {"task_id": "verify", "worker_id": "worker-b", "state": "PENDING"},
        ]}
        initialize_run(self.con, "run-1", schedule, 100)

    def tearDown(self):
        self.con.close()

    def approve(self, task="prepare"):
        return authorize_task(self.con, "run-1", task, "guardian-1",
                              "approved bounded test operation", 101)

    @staticmethod
    def output_hash(value):
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def claim(self, worker_id, timestamp, task="prepare"):
        self.con.execute("UPDATE cdef_workers SET heartbeat_at=? WHERE worker_id=?",
                         (timestamp, worker_id))
        self.con.commit()
        return claim_task(self.con, "run-1", task, worker_id, timestamp)

    def test_guardian_approval_is_required_before_claim(self):
        with self.assertRaisesRegex(LifecycleError, "awaiting_guardian"):
            self.claim("worker-a", 102)
        self.approve()
        lease = claim_task(self.con, "run-1", "prepare", "worker-a", 102)
        self.assertEqual(lease["status"], "leased")
        self.assertFalse(lease["execution_enabled"])
        self.assertTrue(lease["lease_token"])

    def test_only_assigned_worker_can_claim(self):
        self.approve()
        with self.assertRaisesRegex(LifecycleError, "not assigned"):
            self.claim("worker-b", 102)

    def test_stale_worker_cannot_claim(self):
        self.approve()
        self.con.execute("UPDATE cdef_workers SET heartbeat_at=0 WHERE worker_id='worker-a'")
        self.con.commit()
        with self.assertRaisesRegex(LifecycleError, "fresh heartbeat"):
            claim_task(self.con, "run-1", "prepare", "worker-a", 200)

    def test_changed_worker_assignment_invalidates_prior_approval(self):
        self.approve()
        new_caps = json.dumps([{"domain": "quantum", "operations": ["bell-ghz"]}])
        self.con.execute("UPDATE cdef_workers SET capabilities_json=? WHERE worker_id='worker-c'",
                         (new_caps,))
        record_decision(self.con, "run-1", self.request["tasks"][0],
                        {"worker_id": "worker-c", "state": "ONLINE"}, 102)
        initialize_run(self.con, "run-1", {"assignments": [
            {"task_id": "prepare", "worker_id": "worker-c", "state": "READY"},
            {"task_id": "verify", "worker_id": "worker-b", "state": "PENDING"},
        ]}, 102)
        row = self.con.execute(
            "SELECT status,assigned_worker,approval_worker FROM cdef_task_runtime "
            "WHERE run_id='run-1' AND task_id='prepare'"
        ).fetchone()
        self.assertEqual(row["status"], "awaiting_guardian")
        self.assertEqual(row["assigned_worker"], "worker-c")
        self.assertIsNone(row["approval_worker"])
        with self.assertRaisesRegex(LifecycleError, "awaiting_guardian"):
            claim_task(self.con, "run-1", "prepare", "worker-c", 103)
        authorize_task(self.con, "run-1", "prepare", "guardian-1",
                       "reapproved after worker reassignment", 103)
        self.con.execute("UPDATE cdef_workers SET heartbeat_at=103 WHERE worker_id='worker-c'")
        self.con.commit()
        lease = claim_task(self.con, "run-1", "prepare", "worker-c", 103)
        self.assertEqual(lease["status"], "leased")

    def test_dependency_must_be_independently_completed(self):
        self.approve("verify")
        with self.assertRaisesRegex(LifecycleError, "Dependency prepare"):
            self.claim("worker-b", 102, "verify")

    def test_output_requires_lease_and_independent_verification(self):
        self.approve()
        lease = claim_task(self.con, "run-1", "prepare", "worker-a", 102)
        with self.assertRaises(LifecycleError) as invalid_provenance:
            complete_task(self.con, "run-1", "prepare", "worker-a",
                          lease["lease_token"], "attempt-1", {"answer": 42},
                          self.output_hash({"answer": 42}), "unverified", 103)
        self.assertEqual(invalid_provenance.exception.code, "invalid_provenance")
        with self.assertRaises(LifecycleError) as hash_mismatch:
            complete_task(self.con, "run-1", "prepare", "worker-a",
                          lease["lease_token"], "attempt-1", {"answer": 42},
                          "0" * 64, "analytical", 103)
        self.assertEqual(hash_mismatch.exception.code, "output_hash_mismatch")
        result = complete_task(self.con, "run-1", "prepare", "worker-a",
                               lease["lease_token"], "attempt-1", {"answer": 42},
                               self.output_hash({"answer": 42}), "analytical", 103)
        self.assertEqual(result["status"], "awaiting_verification")
        replay = complete_task(self.con, "run-1", "prepare", "worker-a",
                               lease["lease_token"], "attempt-1", {"answer": 42},
                               self.output_hash({"answer": 42}), "analytical", 104)
        self.assertTrue(replay["idempotent_replay"])
        with self.assertRaises(LifecycleError) as idempotency_conflict:
            complete_task(self.con, "run-1", "prepare", "worker-a",
                          lease["lease_token"], "attempt-1", {"answer": 43},
                          self.output_hash({"answer": 43}), "analytical", 104)
        self.assertEqual(idempotency_conflict.exception.code, "idempotency_conflict")
        with self.assertRaisesRegex(LifecycleError, "differ from executing worker"):
            verify_task(self.con, "run-1", "prepare", "worker-a",
                        task_input_fingerprint(self.request["tasks"][0]), {"answer": 42}, 105)
        with self.assertRaisesRegex(LifecycleError, "verification.verify"):
            verify_task(self.con, "run-1", "prepare", "worker-c",
                        task_input_fingerprint(self.request["tasks"][0]), {"answer": 42}, 105)
        verified = verify_task(self.con, "run-1", "prepare", "worker-b",
                               task_input_fingerprint(self.request["tasks"][0]),
                               {"answer": 42}, 106)
        self.assertEqual(verified["status"], "completed")
        self.assertEqual(runtime_snapshot(self.con, "run-1")["tasks"][0]["status"], "completed")

    def test_measured_provenance_requires_measurement_evidence(self):
        self.approve()
        lease = claim_task(self.con, "run-1", "prepare", "worker-a", 102)
        output = {"result": 12}
        with self.assertRaises(LifecycleError) as missing_measurement:
            complete_task(self.con, "run-1", "prepare", "worker-a",
                          lease["lease_token"], "measured-once", output,
                          self.output_hash(output), "measured", 103)
        self.assertEqual(missing_measurement.exception.code, "measurement_evidence_required")

    def test_worker_global_concurrency_limit_applies_across_runs(self):
        self.approve()
        first = claim_task(self.con, "run-1", "prepare", "worker-a", 102)
        extra_request = {"tasks": [
            {"task_id": "extra", "domain": "quantum", "operation": "bell-ghz",
             "inputs": {}, "dependencies": [], "verification_profile": "exact"}
        ]}
        self.con.execute("INSERT INTO cdef_runs VALUES(?,?)",
                         ("run-2", json.dumps(extra_request)))
        initialize_run(self.con, "run-2", {"assignments": [
            {"task_id": "extra", "worker_id": "worker-a", "state": "READY"}
        ]}, 103)
        record_decision(self.con, "run-2", extra_request["tasks"][0],
                        {"worker_id": "worker-a", "state": "ONLINE"}, 103)
        authorize_task(self.con, "run-2", "extra", "guardian-1",
                       "approved second run", 104)
        self.con.execute("UPDATE cdef_workers SET heartbeat_at=104 WHERE worker_id='worker-a'")
        self.con.commit()
        with self.assertRaisesRegex(LifecycleError, "global active-lease limit"):
            claim_task(self.con, "run-2", "extra", "worker-a", 104)

    def test_expired_lease_retries_are_bounded(self):
        self.approve()
        lease1 = claim_task(self.con, "run-1", "prepare", "worker-a", 102)
        lease2 = self.claim("worker-a", lease1["lease_expires"] + 1)
        self.assertEqual(lease2["attempt"], 2)
        lease3 = self.claim("worker-a", lease2["lease_expires"] + 1)
        self.assertEqual(lease3["attempt"], 3)
        with self.assertRaisesRegex(LifecycleError, "exhausted"):
            self.claim("worker-a", lease3["lease_expires"] + 1)

    def test_cancelled_prerequisite_blocks_unstarted_descendants(self):
        cancel_task(self.con, "run-1", "prepare", "guardian-1", "cancel prerequisite", 101)
        snapshot = runtime_snapshot(self.con, "run-1")
        states = {item["task_id"]: item["status"] for item in snapshot["tasks"]}
        self.assertEqual(states["prepare"], "cancelled")
        self.assertEqual(states["verify"], "upstream_blocked")

    def test_schedule_refresh_does_not_reopen_dependency_blocked_descendant(self):
        cancel_task(self.con, "run-1", "prepare", "guardian-1", "cancel prerequisite", 101)
        initialize_run(self.con, "run-1", {"assignments": [
            {"task_id": "prepare", "worker_id": "worker-a", "state": "READY"},
            {"task_id": "verify", "worker_id": "worker-b", "state": "READY"},
        ]}, 102)
        row = self.con.execute(
            "SELECT status,assigned_worker FROM cdef_task_runtime "
            "WHERE run_id='run-1' AND task_id='verify'"
        ).fetchone()
        self.assertEqual(row["status"], "upstream_blocked")
        self.assertIsNone(row["assigned_worker"])

    def test_stale_expiry_observation_cannot_overwrite_committed_completion(self):
        from cdef_lifecycle import _expire_lease
        self.approve()
        lease = self.claim("worker-a", 102)
        stale_row = self.con.execute(
            "SELECT * FROM cdef_task_runtime WHERE run_id='run-1' AND task_id='prepare'"
        ).fetchone()
        output = {"answer": 73}
        complete_task(self.con, "run-1", "prepare", "worker-a", lease["lease_token"],
                      "race-winner", output, self.output_hash(output), "analytical", 103)
        after = _expire_lease(self.con, stale_row, lease["lease_expires"] + 1)
        self.assertEqual(after["status"], "awaiting_verification")
        self.assertFalse(any(
            event["event"] == "lease_expired"
            for event in runtime_snapshot(self.con, "run-1")["audit_events"]
        ))

    def test_lease_expires_at_exact_deadline(self):
        self.approve()
        lease1 = self.claim("worker-a", 102)
        lease2 = self.claim("worker-a", lease1["lease_expires"])
        self.assertEqual(lease2["attempt"], 2)
        self.assertEqual(lease2["lease_expires"], lease1["lease_expires"] + 90)

    def test_completion_at_exact_deadline_is_rejected_and_expiry_committed(self):
        self.approve()
        lease = self.claim("worker-a", 102)
        output = {"answer": 19}
        with self.assertRaisesRegex(LifecycleError, "Lease expired"):
            complete_task(self.con, "run-1", "prepare", "worker-a", lease["lease_token"],
                          "deadline-case", output, self.output_hash(output), "analytical",
                          lease["lease_expires"])
        row = self.con.execute(
            "SELECT status,lease_hash,lease_expires FROM cdef_task_runtime "
            "WHERE run_id='run-1' AND task_id='prepare'"
        ).fetchone()
        self.assertEqual(row["status"], "approved")
        self.assertIsNone(row["lease_hash"])
        self.assertIsNone(row["lease_expires"])
        self.assertTrue(any(
            event["event"] == "lease_expired"
            for event in runtime_snapshot(self.con, "run-1")["audit_events"]
        ))

    def test_retry_exhaustion_cascades_to_dependent_tasks(self):
        self.approve()
        lease1 = self.claim("worker-a", 102)
        lease2 = self.claim("worker-a", lease1["lease_expires"] + 1)
        lease3 = self.claim("worker-a", lease2["lease_expires"] + 1)
        with self.assertRaisesRegex(LifecycleError, "exhausted"):
            self.claim("worker-a", lease3["lease_expires"] + 1)
        states = {item["task_id"]: item["status"]
                  for item in runtime_snapshot(self.con, "run-1")["tasks"]}
        self.assertEqual(states["prepare"], "failed")
        self.assertEqual(states["verify"], "upstream_blocked")
        self.assertTrue(any(event["event"] == "dependency_blocked"
                            for event in snapshot["audit_events"]))

    def test_failed_independent_verification_blocks_dependent_task(self):
        self.approve()
        lease = self.claim("worker-a", 102)
        output = {"answer": 42}
        complete_task(self.con, "run-1", "prepare", "worker-a", lease["lease_token"],
                      "fail-case", output, self.output_hash(output), "analytical", 103)
        checked = verify_task(
            self.con, "run-1", "prepare", "worker-b",
            task_input_fingerprint(self.request["tasks"][0]), {"answer": 43}, 104,
        )
        self.assertEqual(checked["status"], "failed")
        self.assertFalse(checked["match"])
        states = {item["task_id"]: item["status"]
                  for item in runtime_snapshot(self.con, "run-1")["tasks"]}
        self.assertEqual(states["prepare"], "failed")
        self.assertEqual(states["verify"], "upstream_blocked")

    def test_cancellation_invalidates_live_lease(self):
        self.approve()
        lease = claim_task(self.con, "run-1", "prepare", "worker-a", 102)
        cancelled = cancel_task(self.con, "run-1", "prepare", "guardian-1", "stop requested", 103)
        self.assertEqual(cancelled["status"], "cancelled")
        with self.assertRaisesRegex(LifecycleError, "state is cancelled"):
            complete_task(self.con, "run-1", "prepare", "worker-a",
                          lease["lease_token"], "attempt-1", {"answer": 42},
                          self.output_hash({"answer": 42}), "analytical", 104)

    def test_audit_chain_links_each_event(self):
        self.approve()
        lease = claim_task(self.con, "run-1", "prepare", "worker-a", 102)
        complete_task(self.con, "run-1", "prepare", "worker-a",
                      lease["lease_token"], "attempt-1", {"answer": 1},
                      self.output_hash({"answer": 1}), "simulated", 103)
        events = runtime_snapshot(self.con, "run-1")["audit_events"]
        self.assertGreaterEqual(len(events), 3)
        for previous, current in zip(events, events[1:]):
            self.assertEqual(current["previous_hash"], previous["event_hash"])
        self.assertTrue(verify_audit_chain(self.con, "run-1"))
        trusted_head = audit_head(self.con, "run-1")
        self.con.execute("DELETE FROM cdef_audit_events WHERE id=(SELECT MAX(id) FROM cdef_audit_events WHERE run_id='run-1')")
        self.assertTrue(verify_audit_chain(self.con, "run-1"))
        self.assertFalse(verify_audit_chain(self.con, "run-1", expected_head=trusted_head))
        self.con.execute("UPDATE cdef_audit_events SET details_json='{}' WHERE id=1")
        self.assertFalse(verify_audit_chain(self.con, "run-1"))


    def test_completion_requires_matching_sha256_and_allowed_provenance(self):
        self.approve()
        lease = claim_task(self.con, "run-1", "prepare", "worker-a", 102)
        with self.assertRaisesRegex(LifecycleError, "outputHash"):
            complete_task(self.con, "run-1", "prepare", "worker-a",
                          lease["lease_token"], "attempt-1", {"answer": 9}, None, "analytical", 103)
        with self.assertRaisesRegex(LifecycleError, "provenance"):
            complete_task(self.con, "run-1", "prepare", "worker-a",
                          lease["lease_token"], "attempt-1", {"answer": 9},
                          self.output_hash({"answer": 9}), "invented", 103)
        with self.assertRaisesRegex(LifecycleError, "does not match"):
            complete_task(self.con, "run-1", "prepare", "worker-a",
                          lease["lease_token"], "attempt-1", {"answer": 9}, "0" * 64, "analytical", 103)

    def test_idempotency_key_cannot_be_reused_for_different_output(self):
        self.approve()
        lease = claim_task(self.con, "run-1", "prepare", "worker-a", 102)
        complete_task(self.con, "run-1", "prepare", "worker-a",
                      lease["lease_token"], "same-key", {"answer": 1},
                      self.output_hash({"answer": 1}), "analytical", 103)
        with self.assertRaisesRegex(LifecycleError, "different output"):
            complete_task(self.con, "run-1", "prepare", "worker-a",
                          lease["lease_token"], "same-key", {"answer": 2},
                          self.output_hash({"answer": 2}), "analytical", 104)


if __name__ == "__main__":
    unittest.main()

    def test_independent_replay_mismatch_fails_task_and_blocks_descendants(self):
        self.approve()
        lease = self.claim("worker-a", 102)
        output = {"answer": 42}
        complete_task(self.con, "run-1", "prepare", "worker-a", lease["lease_token"],
                      "mismatch-case", output, self.output_hash(output), "analytical", 103)
        checked = verify_task(
            self.con, "run-1", "prepare", "worker-b",
            task_input_fingerprint(self.request["tasks"][0]),
            {"answer": 43}, 104,
        )
        self.assertEqual(checked["status"], "failed")
        self.assertFalse(checked["match"])
        states = {item["task_id"]: item["status"]
                  for item in runtime_snapshot(self.con, "run-1")["tasks"]}
        self.assertEqual(states["verify"], "upstream_blocked")

    def test_replay_with_different_input_fingerprint_is_rejected(self):
        self.approve()
        lease = self.claim("worker-a", 102)
        output = {"answer": 42}
        complete_task(self.con, "run-1", "prepare", "worker-a", lease["lease_token"],
                      "input-mismatch", output, self.output_hash(output), "analytical", 103)
        with self.assertRaisesRegex(LifecycleError, "exact task inputs"):
            verify_task(self.con, "run-1", "prepare", "worker-b",
                        "0" * 64, output, 104)
