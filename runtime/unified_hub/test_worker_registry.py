"""Tests for heartbeat liveness and deterministic, allowlisted CDEF scheduling."""
import sqlite3
import unittest

from worker_registry import (
    WorkerRegistryError, build_schedule, ensure_worker_tables, find_capable,
    heartbeat_worker, list_workers, register_worker, sweep_workers, validate_worker,
)


class WorkerRegistryTests(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        self.con.execute("CREATE TABLE cdef_runs(run_id TEXT PRIMARY KEY)")
        ensure_worker_tables(self.con)

    def tearDown(self):
        self.con.close()

    def worker(self, worker_id="worker-a", domain="quantum", operations=None, capacity=2):
        return {
            "worker_id": worker_id,
            "capabilities": [{"domain": domain, "operations": operations or ["bell-ghz", "verify"]}],
            "max_concurrency": capacity,
            "metadata": {"runtime": "test"},
        }

    def request(self, tasks):
        return {"run_id": "run-1", "topological_order": [t["task_id"] for t in tasks],
                "request": {"tasks": tasks}}

    def test_registration_and_heartbeat_persist_online_state(self):
        registered = register_worker(self.con, self.worker(), 100)
        self.assertEqual(registered["state"], "ONLINE")
        self.assertTrue(heartbeat_worker(self.con, "worker-a", 120))
        listed = list_workers(self.con, 120)[0]
        self.assertEqual(listed["heartbeat_at"], 120)
        self.assertEqual(listed["missed_heartbeats"], 0)
        self.assertEqual(listed["state"], "ONLINE")

    def test_sweep_marks_suspect_after_90_seconds(self):
        register_worker(self.con, self.worker(), 100)
        self.assertEqual(list_workers(self.con, 191)[0]["state"], "SUSPECT")

    def test_sweep_marks_offline_after_180_seconds(self):
        register_worker(self.con, self.worker(), 100)
        self.assertEqual(list_workers(self.con, 281)[0]["state"], "OFFLINE")

    def test_heartbeat_recovers_offline_worker(self):
        register_worker(self.con, self.worker(), 100)
        sweep_workers(self.con, 281)
        self.assertTrue(heartbeat_worker(self.con, "worker-a", 282))
        self.assertEqual(list_workers(self.con, 282)[0]["state"], "ONLINE")

    def test_recovery_heartbeat_sweeps_offline_assignments_before_online(self):
        register_worker(self.con, self.worker(), 100)
        self.con.execute("""CREATE TABLE cdef_task_runtime(
            run_id TEXT, task_id TEXT, status TEXT, assigned_worker TEXT,
            worker_id TEXT, lease_hash TEXT, lease_expires INTEGER,
            approval_actor TEXT, approval_reason TEXT, approval_worker TEXT,
            updated_at INTEGER)""")
        self.con.execute("""INSERT INTO cdef_task_runtime VALUES(
            'run-1','approved-task','approved','worker-a',NULL,NULL,NULL,
            'guardian','approved','worker-a',100)""")
        self.assertTrue(heartbeat_worker(self.con, "worker-a", 281))
        worker = list_workers(self.con, 281)[0]
        task = self.con.execute("SELECT * FROM cdef_task_runtime").fetchone()
        self.assertEqual(worker["state"], "ONLINE")
        self.assertEqual(task["status"], "awaiting_guardian")
        self.assertIsNone(task["assigned_worker"])
        self.assertIsNone(task["approval_worker"])

    def test_offline_worker_releases_unstarted_assignments(self):
        register_worker(self.con, self.worker(), 100)
        self.con.execute("""CREATE TABLE cdef_task_runtime(
            run_id TEXT, task_id TEXT, status TEXT, assigned_worker TEXT,
            worker_id TEXT, lease_hash TEXT, lease_expires INTEGER,
            approval_actor TEXT, approval_reason TEXT, approval_worker TEXT,
            updated_at INTEGER)""")
        self.con.executemany("INSERT INTO cdef_task_runtime VALUES(?,?,?,?,?,?,?,?,?,?,?)", [
            ("run-1", "leased-task", "leased", "worker-a", "worker-a", "hash", 150, "guardian", "ok", "worker-a", 100),
            ("run-1", "approved-task", "approved", "worker-a", None, None, None, "guardian", "ok", "worker-a", 100),
        ])
        result = sweep_workers(self.con, 281)
        self.assertEqual(result["leases_released"], 2)
        rows = self.con.execute("SELECT status,assigned_worker,lease_hash FROM cdef_task_runtime").fetchall()
        self.assertTrue(all(row["status"] == "awaiting_guardian" for row in rows))
        self.assertTrue(all(row["assigned_worker"] is None and row["lease_hash"] is None for row in rows))

    def test_rejects_worker_capability_outside_guardian_allowlist(self):
        invalid = self.worker(operations=["shell.exec"])
        with self.assertRaisesRegex(WorkerRegistryError, "Guardian-allowlisted"):
            validate_worker(invalid)

    def test_rejects_invalid_capacity_and_empty_capabilities(self):
        with self.assertRaises(WorkerRegistryError):
            validate_worker(self.worker(capacity=0))
        invalid = self.worker()
        invalid["capabilities"] = []
        with self.assertRaises(WorkerRegistryError):
            validate_worker(invalid)

    def test_find_capable_returns_only_online_matching_workers(self):
        register_worker(self.con, self.worker(), 100)
        register_worker(self.con, self.worker("worker-b", operations=["verify"]), 100)
        workers = list_workers(self.con, 100)
        self.assertEqual([w["worker_id"] for w in find_capable(workers, "quantum", "bell-ghz")],
                         ["worker-a"])
        self.assertEqual([w["worker_id"] for w in find_capable(workers, "quantum", "bell-ghz", ["verify"])], ["worker-a"])
        self.assertEqual(find_capable(workers, "quantum", "bell-ghz", ["laplace-div"]), [])
        self.assertEqual([w["worker_id"] for w in find_capable(workers, "quantum", "bell-ghz", ["bell-ghz"])],
                         ["worker-a"])

    def test_scheduler_only_assigns_allowlisted_operations_and_never_dispatches(self):
        worker = register_worker(self.con, self.worker(), 100)
        tasks = [
            {"task_id": "a", "domain": "quantum", "operation": "bell-ghz", "dependencies": []},
            {"task_id": "b", "domain": "quantum", "operation": "shell.exec", "dependencies": ["a"]},
        ]
        result = build_schedule(self.request(tasks), [worker], 100)
        self.assertEqual([a["state"] for a in result["assignments"]], ["PENDING_GUARDIAN", "BLOCKED"])
        self.assertEqual(result["assignments"][1]["reason"], "OPERATION_NOT_ALLOWLISTED")
        self.assertFalse(result["dispatch_enabled"])
        self.assertFalse(result["worker_contacted"])

    def test_blocked_dependency_cascades_downstream(self):
        worker = register_worker(self.con, self.worker(), 100)
        tasks = [
            {"task_id": "a", "domain": "quantum", "operation": "unknown", "dependencies": []},
            {"task_id": "b", "domain": "quantum", "operation": "verify", "dependencies": ["a"]},
        ]
        result = build_schedule(self.request(tasks), [worker], 100)
        self.assertEqual(result["assignments"][1]["state"], "BLOCKED")
        self.assertEqual(result["assignments"][1]["reason"], "UPSTREAM_BLOCKED")

    def test_scheduler_is_deterministic_for_same_plan_and_registry(self):
        worker_b = register_worker(self.con, self.worker("worker-b"), 100)
        worker_a = register_worker(self.con, self.worker("worker-a"), 100)
        tasks = [{"task_id": "a", "domain": "quantum", "operation": "bell-ghz", "dependencies": []}]
        one = build_schedule(self.request(tasks), [worker_b, worker_a], 100)
        two = build_schedule(self.request(tasks), [worker_a, worker_b], 100)
        self.assertEqual(one, two)
        self.assertEqual(one["assignments"][0]["worker_id"], "worker-a")
        self.assertEqual(one["unschedulable_count"], 0)


    def test_offline_sweep_releases_active_lease(self):
        register_worker(self.con, self.worker(), 100)
        self.con.execute("""CREATE TABLE cdef_task_runtime(
            run_id TEXT, task_id TEXT, status TEXT, assigned_worker TEXT, worker_id TEXT,
            lease_hash TEXT, lease_expires INTEGER, approval_actor TEXT, approval_reason TEXT,
            approval_worker TEXT, updated_at INTEGER, PRIMARY KEY(run_id, task_id))""")
        self.con.execute("""INSERT INTO cdef_task_runtime VALUES(
            'run-1','task-a','leased','worker-a','worker-a','lease-hash',250,
            'guardian','approved','worker-a',100)""")
        result = sweep_workers(self.con, 281)
        row = self.con.execute("SELECT * FROM cdef_task_runtime").fetchone()
        self.assertEqual(result["offline"], 1)
        self.assertEqual(result["leases_released"], 1)
        self.assertEqual(row["status"], "awaiting_guardian")
        self.assertIsNone(row["lease_hash"])
        self.assertIsNone(row["assigned_worker"])


if __name__ == "__main__":
    unittest.main()
