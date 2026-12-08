"""HTTP integration tests for persisted CDEF plans."""
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

import server


def request_payload():
    return {
        "schema_version": "1.0.0",
        "run_id": "http-run-001",
        "objective": "Persist a validated two-step plan",
        "tasks": [
            {
                "task_id": "prepare",
                "domain": "classical",
                "operation": "prepare",
                "inputs": {"value": 5},
                "dependencies": [],
                "verification_profile": "exact",
            },
            {
                "task_id": "verify",
                "domain": "verification",
                "operation": "check",
                "inputs": {},
                "dependencies": ["prepare"],
                "verification_profile": "independent",
            },
        ],
    }


class CdefHubRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(server, "DB_PATH", Path(self.temp.name) / "hub.sqlite3")
        self.db_patch.start()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:%s" % self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)
        self.db_patch.stop()
        self.temp.cleanup()

    def request(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = Request(
            self.base + path, data=data, method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(req, timeout=2) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_post_validates_and_persists_plan_without_dispatch(self):
        status, created = self.request("POST", "/v1/cdef/runs", request_payload())
        self.assertEqual(status, 201)
        self.assertEqual(created["status"], "validated")
        self.assertFalse(created["execution_enabled"])
        self.assertEqual(created["topological_order"], ["prepare", "verify"])
        self.assertEqual(len(created["input_hash"]), 64)

        status, fetched = self.request("GET", "/v1/cdef/runs/http-run-001")
        self.assertEqual(status, 200)
        self.assertEqual(fetched["request"]["run_id"], "http-run-001")
        self.assertEqual(fetched["input_hash"], created["input_hash"])

    def test_lists_persisted_plans(self):
        self.request("POST", "/v1/cdef/runs", request_payload())
        status, body = self.request("GET", "/v1/cdef/runs")
        self.assertEqual(status, 200)
        self.assertEqual([run["run_id"] for run in body["runs"]], ["http-run-001"])

    def test_rejects_invalid_dag_without_persisting(self):
        invalid = request_payload()
        invalid["tasks"][0]["dependencies"] = ["verify"]
        status, body = self.request("POST", "/v1/cdef/runs", invalid)
        self.assertEqual(status, 400)
        self.assertEqual(body["error"], "invalid_cdef_request")
        status, listing = self.request("GET", "/v1/cdef/runs")
        self.assertEqual(status, 200)
        self.assertEqual(listing["runs"], [])

    def test_rejects_duplicate_run_id(self):
        self.request("POST", "/v1/cdef/runs", request_payload())
        status, body = self.request("POST", "/v1/cdef/runs", request_payload())
        self.assertEqual(status, 409)
        self.assertEqual(body["error"], "cdef_run_already_exists")

    def test_register_worker_and_persist_schedule_proposal(self):
        worker = {
            "worker_id": "local-classical-1",
            "capabilities": [{"domain": "classical", "operations": ["prepare"]},
                             {"domain": "verification", "operations": ["check"]}],
            "max_concurrency": 2,
            "metadata": {"runtime": "test"},
        }
        status, registered = self.request("POST", "/v1/cdef/workers", worker)
        self.assertEqual(status, 201)
        self.assertEqual(registered["state"], "active")

        status, _ = self.request("POST", "/v1/cdef/runs", request_payload())
        self.assertEqual(status, 201)
        status, schedule = self.request("POST", "/v1/cdef/runs/http-run-001/schedule", {})
        self.assertEqual(status, 200)
        self.assertFalse(schedule["dispatch_enabled"])
        self.assertFalse(schedule["worker_contacted"])
        self.assertEqual([a["state"] for a in schedule["assignments"]],
                         ["ready", "blocked_on_dependencies"])

        status, saved = self.request("GET", "/v1/cdef/runs/http-run-001/schedule")
        self.assertEqual(status, 200)
        self.assertEqual(saved, schedule)

    def test_worker_heartbeat_and_listing(self):
        worker = {
            "worker_id": "heartbeat-worker",
            "capabilities": [{"domain": "classical", "operations": ["analyze"]}],
            "max_concurrency": 1,
        }
        self.assertEqual(self.request("POST", "/v1/cdef/workers", worker)[0], 201)
        status, heartbeat = self.request("POST", "/v1/cdef/workers/heartbeat-worker/heartbeat", {})
        self.assertEqual(status, 200)
        self.assertEqual(heartbeat["state"], "active")
        status, listing = self.request("GET", "/v1/cdef/workers")
        self.assertEqual(status, 200)
        self.assertEqual(listing["workers"][0]["worker_id"], "heartbeat-worker")


if __name__ == "__main__":
    unittest.main()
