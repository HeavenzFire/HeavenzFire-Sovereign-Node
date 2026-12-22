"""Cross-runtime conformance tests driven by cdef-conformance-v1.json."""
import json
import sqlite3
import unittest
from pathlib import Path

from contracts import ContractError, validate_execution_request
from guardian import evaluate_task
from worker_registry import (
    ensure_worker_tables, find_capable, list_workers, register_worker, WorkerRegistryError, build_schedule,
)

FIXTURE = json.loads(Path(__file__).with_name("cdef-conformance-v1.json").read_text(encoding="utf-8"))


class CDEFConformanceTests(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        self.con.execute("CREATE TABLE cdef_runs(run_id TEXT PRIMARY KEY)")
        ensure_worker_tables(self.con)
        for worker in FIXTURE["workers"]:
            register_worker(self.con, {
                "worker_id": worker["worker_id"],
                "capabilities": [{"domain": domain, "operations": worker["operations"]}
                                 for domain in worker["domains"]],
                "max_concurrency": worker.get("max_concurrency", 1),
                "metadata": {"source": "shared-conformance-fixture"},
            }, FIXTURE["clock"]["registered_at"])

    def tearDown(self):
        self.con.close()

    def test_worker_capacity_validation_matches_shared_vectors(self):
        for case in FIXTURE["worker_capacity_cases"]:
            with self.subTest(case=case["name"]):
                payload = {
                    "worker_id": case["worker_id"],
                    "capabilities": [{"domain": "quantum", "operations": ["bell-ghz"]}],
                    "metadata": {},
                    **case["input"],
                }
                if case["expected_valid"]:
                    worker = register_worker(self.con, payload, FIXTURE["clock"]["registered_at"])
                    self.assertEqual(worker["max_concurrency"], case["expected"])
                    stored = {w["worker_id"]: w for w in list_workers(
                        self.con, FIXTURE["clock"]["registered_at"]
                    )}[case["worker_id"]]
                    self.assertEqual(stored["max_concurrency"], case["expected"])
                else:
                    with self.assertRaises(WorkerRegistryError):
                        register_worker(self.con, payload, FIXTURE["clock"]["registered_at"])

    def test_worker_capacity_scheduling_matches_shared_vectors(self):
        for case in FIXTURE["capacity_scheduling_cases"]:
            with self.subTest(case=case["name"]):
                con = sqlite3.connect(":memory:")
                con.row_factory = sqlite3.Row
                con.execute("CREATE TABLE cdef_runs(run_id TEXT PRIMARY KEY)")
                ensure_worker_tables(con)
                worker = case["worker"]
                register_worker(con, {
                    "worker_id": worker["worker_id"],
                    "capabilities": [{"domain": worker["domain"],
                                      "operations": [worker["operation"]]}],
                    "max_concurrency": worker["max_concurrency"],
                    "metadata": {},
                }, FIXTURE["clock"]["registered_at"])
                workers = list_workers(con, FIXTURE["clock"]["registered_at"])
                tasks = [{"task_id": task_id, "domain": worker["domain"],
                          "operation": worker["operation"], "dependencies": []}
                         for task_id in case["tasks"]]
                request = {
                    "run_id": "capacity-" + case["name"],
                    "request": {"tasks": tasks},
                    "topological_order": case["tasks"],
                }
                result = build_schedule(request, workers, FIXTURE["clock"]["registered_at"])
                assigned = [item for item in result["assignments"]
                            if item["worker_id"] == worker["worker_id"]]
                unassigned = [item for item in result["assignments"]
                              if item["worker_id"] is None]
                self.assertEqual(len(assigned), case["expected_assigned_count"])
                self.assertEqual(len(unassigned), case["expected_unassigned_count"])
                con.close()

    def test_capability_matching_and_ordering(self):
        workers = list_workers(self.con, FIXTURE["clock"]["registered_at"])
        for case in FIXTURE["capability_queries"]:
            with self.subTest(case=case):
                actual = [w["worker_id"] for w in find_capable(
                    workers, case["domain"], case["operation"], case["required"]
                )]
                self.assertEqual(actual, case["expected"])

    def test_liveness_threshold_boundaries(self):
        for case in FIXTURE["liveness"]:
            with self.subTest(age=case["age_seconds"]):
                con = sqlite3.connect(":memory:")
                con.row_factory = sqlite3.Row
                con.execute("CREATE TABLE cdef_runs(run_id TEXT PRIMARY KEY)")
                ensure_worker_tables(con)
                registered = FIXTURE["clock"]["registered_at"]
                register_worker(con, {
                    "worker_id": "heartbeat-worker",
                    "capabilities": [{"domain": "quantum", "operations": ["bell-ghz"]}],
                    "max_concurrency": 1, "metadata": {},
                }, registered)
                actual = list_workers(con, registered + case["age_seconds"])[0]["state"]
                self.assertEqual(actual, case["expected"])
                con.close()

    def test_dag_order_and_cycle_match_shared_vectors(self):
        for case in FIXTURE["dag_cases"]:
            with self.subTest(case=case["name"]):
                if "expected_error" in case:
                    request = {
                        "schema_version": "1.0.0", "run_id": "conformance-dag",
                        "objective": "Shared DAG vector",
                        "tasks": [{"task_id": t["task_id"], "domain": "test",
                                   "operation": "verify", "inputs": {},
                                   "dependencies": t["dependencies"],
                                   "verification_profile": "exact"}
                                  for t in case["tasks"]],
                    }
                    with self.assertRaises(ContractError) as raised:
                        validate_execution_request(request)
                    self.assertEqual(raised.exception.code, case["expected_error"])
                else:
                    request = {
                        "schema_version": "1.0.0", "run_id": "conformance-dag",
                        "objective": "Shared DAG vector",
                        "tasks": [{"task_id": t["task_id"], "domain": "test",
                                   "operation": "verify", "inputs": {},
                                   "dependencies": t["dependencies"],
                                   "verification_profile": "exact"}
                                  for t in case["tasks"]],
                    }
                    result = validate_execution_request(request)
                    self.assertEqual(result["topological_order"], case["expected_order"])

    def test_guardian_decisions_match_shared_vectors(self):
        worker_by_state = {
            "ONLINE": {"worker_id": "fixture-worker", "state": "ONLINE"},
            "OFFLINE": {"worker_id": "fixture-worker", "state": "OFFLINE"},
        }
        for case in FIXTURE["guardian_cases"]:
            with self.subTest(case=case["name"]):
                allowed, reason = evaluate_task(case["task"], worker_by_state[case["worker_state"]])
                self.assertEqual(allowed, case["expected_allowed"])
                self.assertEqual(reason, case["expected_reason"])


if __name__ == "__main__":
    unittest.main()
