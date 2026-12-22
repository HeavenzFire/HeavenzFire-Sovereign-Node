"""Fail-closed Guardian policy tests."""
import sqlite3
import unittest

from guardian import ensure_guardian_tables, evaluate_task, latest_decision, record_decision


class GuardianTests(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        ensure_guardian_tables(self.con)
        self.worker = {"worker_id": "worker-a", "state": "ONLINE"}
        self.task = {"task_id": "t1", "domain": "quantum", "operation": "bell-ghz", "inputs": {}}

    def tearDown(self):
        self.con.close()

    def test_allowlisted_task_with_known_worker_is_approved(self):
        self.assertEqual(evaluate_task(self.task, self.worker), (True, "GUARDIAN_APPROVED"))

    def test_invalid_contract_is_denied(self):
        self.assertEqual(evaluate_task({"task_id": "t1"}, self.worker)[1], "INVALID_CONTRACT")

    def test_non_allowlisted_operation_is_denied(self):
        task = {**self.task, "operation": "shell.exec"}
        self.assertEqual(evaluate_task(task, self.worker)[1], "OPERATION_NOT_ALLOWLISTED")

    def test_energy_claim_without_measured_evidence_is_denied(self):
        task = {**self.task, "energy_claimed": True}
        self.assertEqual(evaluate_task(task, self.worker)[1], "ENERGY_CLAIM_WITHOUT_MEASUREMENT")

    def test_model_output_cannot_be_promoted_to_command(self):
        task = {**self.task, "exec_as_command": True}
        self.assertEqual(evaluate_task(task, self.worker)[1], "MODEL_OUTPUT_CANNOT_BE_COMMAND")

    def test_unknown_worker_is_denied(self):
        self.assertEqual(evaluate_task(self.task, None)[1], "UNKNOWN_WORKER")

    def test_inference_requires_model_identifier(self):
        task = {**self.task, "operation": "inference.chat"}
        self.assertEqual(evaluate_task(task, self.worker)[1], "INFERENCE_MODEL_REQUIRED")
        task["inputs"] = {"model": "local-qwen"}
        self.assertTrue(evaluate_task(task, self.worker)[0])

    def test_decisions_are_persisted_with_plan_task_and_timestamp(self):
        decision = record_decision(self.con, "run-1", self.task, self.worker, 123)
        self.assertTrue(decision["allowed"])
        self.assertEqual(latest_decision(self.con, "run-1", "t1")["timestamp"], 123)
        self.assertEqual(latest_decision(self.con, "run-1", "t1")["worker_id"], "worker-a")


if __name__ == "__main__":
    unittest.main()
