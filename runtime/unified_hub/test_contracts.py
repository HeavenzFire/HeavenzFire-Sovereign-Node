"""Tests for CDEF request contracts and DAG validation."""
import unittest

from contracts import ContractError, sha256_json, validate_execution_request


def valid_request():
    return {
        "schema_version": "1.0.0",
        "run_id": "run-001",
        "objective": "Validate a simple cross-domain workload",
        "tasks": [
            {
                "task_id": "analyze",
                "domain": "classical",
                "operation": "analyze",
                "inputs": {"value": 7},
                "dependencies": [],
                "verification_profile": "exact",
            },
            {
                "task_id": "verify",
                "domain": "verification",
                "operation": "compare",
                "inputs": {"baseline": "analyze"},
                "dependencies": ["analyze"],
                "verification_profile": "independent",
            },
        ],
    }


class CdefContractTests(unittest.TestCase):
    def test_valid_request_returns_stable_topological_order(self):
        result = validate_execution_request(valid_request())
        self.assertEqual(result["validation"], "passed")
        self.assertEqual(result["topological_order"], ["analyze", "verify"])
        self.assertFalse(result["execution_enabled"])
        self.assertEqual(len(result["input_hash"]), 64)

    def test_hash_is_independent_of_object_key_order(self):
        self.assertEqual(sha256_json({"a": 1, "b": 2}), sha256_json({"b": 2, "a": 1}))

    def test_rejects_duplicate_task_ids(self):
        request = valid_request()
        request["tasks"][1]["task_id"] = "analyze"
        with self.assertRaisesRegex(ContractError, "duplicate task_id"):
            validate_execution_request(request)

    def test_rejects_unknown_dependency(self):
        request = valid_request()
        request["tasks"][1]["dependencies"] = ["missing"]
        with self.assertRaisesRegex(ContractError, "unknown task"):
            validate_execution_request(request)

    def test_rejects_dependency_cycle(self):
        request = valid_request()
        request["tasks"][0]["dependencies"] = ["verify"]
        with self.assertRaisesRegex(ContractError, "cycle"):
            validate_execution_request(request)

    def test_rejects_duplicate_dependencies(self):
        request = valid_request()
        request["tasks"][1]["dependencies"] = ["analyze", "analyze"]
        with self.assertRaisesRegex(ContractError, "cannot contain duplicates"):
            validate_execution_request(request)

    def test_rejects_non_json_nan(self):
        request = valid_request()
        request["tasks"][0]["inputs"]["bad"] = float("nan")
        with self.assertRaises(ContractError):
            validate_execution_request(request)

    def test_rejects_wrong_schema_version(self):
        request = valid_request()
        request["schema_version"] = "0.9.0"
        with self.assertRaisesRegex(ContractError, "schema_version"):
            validate_execution_request(request)


    def test_dependency_cycle_has_explicit_dag_cycle_code(self):
        request = valid_request()
        request["tasks"][0]["dependencies"] = ["verify"]
        request["tasks"][1]["dependencies"] = ["analyze"]
        with self.assertRaises(ContractError) as caught:
            validate_execution_request(request)
        self.assertEqual(caught.exception.code, "DAG_CYCLE")


if __name__ == "__main__":
    unittest.main()
