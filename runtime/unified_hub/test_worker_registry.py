"""Tests for worker registration and deterministic CDEF schedule proposals."""
import sqlite3
import unittest

from worker_registry import (
    WorkerRegistryError, build_schedule, ensure_worker_tables,
    heartbeat_worker, list_workers, register_worker, validate_worker,
)


class WorkerRegistryTests(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        self.con.execute("CREATE TABLE cdef_runs(run_id TEXT PRIMARY KEY)")
        ensure_worker_tables(self.con)

    def tearDown(self):
        self.con.close()

    def worker(self, worker_id="worker-a", domain="classical", operations=None, capacity=2):
        return {
            "worker_id": worker_id,
            "capabilities": [{"domain": domain, "operations": operations or ["analyze", "prepare"]}],
            "max_concurrency": capacity,
            "metadata": {"runtime": "test"},
        }

    def test_registration_and_heartbeat_are_persisted(self):
        register_worker(self.con, self.worker(), 100)
        self.assertTrue(heartbeat_worker(self.con, "worker-a", 120))
        self.assertEqual(list_workers(self.con, 120)[0]["heartbeat_at"], 120)

    def test_stale_worker_is_not_active(self):
        register_worker(self.con, self.worker(), 100)
        self.assertEqual(list_workers(self.con, 191)[0]["state"], "stale")

    def test_rejects_invalid_capacity(self):
        payload = self.worker(capacity=0)
        with self.assertRaises(WorkerRegistryError):
            validate_worker(payload)

    def test_rejects_empty_capabilities(self):
        payload = self.worker()
        payload["capabilities"] = []
        with self.assertRaises(WorkerRegistryError):
            validate_worker(payload)

    def test_scheduler_assigns_ready_and_dependency_blocked_tasks_without_dispatch(self):
        worker = register_worker(self.con, self.worker(), 100)
        request = {
            "run_id": "run-1",
            "topological_order": ["prepare", "analyze"],
            "request": {"tasks": [
                {"task_id": "prepare", "domain": "classical", "operation": "prepare", "dependencies": []},
                {"task_id": "analyze", "domain": "classical", "operation": "analyze", "dependencies": ["prepare"]},
            ]},
        }
        result = build_schedule(request, [worker], 100)
        self.assertEqual([a["state"] for a in result["assignments"]],
                         ["ready", "blocked_on_dependencies"])
        self.assertFalse(result["dispatch_enabled"])
        self.assertFalse(result["worker_contacted"])

    def test_scheduler_marks_missing_capability_unschedulable(self):
        worker = register_worker(self.con, self.worker(operations=["prepare"]), 100)
        request = {
            "run_id": "run-2",
            "topological_order": ["analyze"],
            "request": {"tasks": [
                {"task_id": "analyze", "domain": "quantum", "operation": "simulate", "dependencies": []},
            ]},
        }
        result = build_schedule(request, [worker], 100)
        self.assertEqual(result["status"], "partially_schedulable")
        self.assertEqual(result["assignments"][0]["state"], "unschedulable")


if __name__ == "__main__":
    unittest.main()
