# PR #5 — CDEF Worker Runtime

PR #5 is stacked on PR #4 ('codex/cdef-contract-validation') and must remain a draft until its own GitHub Actions checks pass. Do not merge either PR as part of this change.

## Implementation location

This repository's Unified Hub is Python 3.12 + SQLite, not a Node.js service. The runtime is implemented in runtime/unified_hub/ and integrated into server.py; a parallel .cjs implementation would not be used by the running server.

Key files:
- worker_registry.py — persistent worker registration, heartbeat state, capability matching, deterministic non-executing scheduling.
- guardian.py — fail-closed operation and input policy, persisted decision log.
- cdef_lifecycle.py — approval gate, bounded leases, result hash/provenance validation, cancellation, independent verification, hash-chained audit.
- server.py — authenticated HTTP routes and SQLite wiring.
- test_worker_registry.py, test_guardian.py, test_cdef_lifecycle.py, test_cdef_routes.py — contract and HTTP tests.

## Test locally

From the repository root:

    python -m unittest discover -s runtime/unified_hub -v

The test runner reports the exact test count and ends with OK when all tests pass. Do not substitute a success message unless the command exits successfully.

## HTTP endpoints

- POST /v1/cdef/workers/register
- POST /v1/cdef/workers/heartbeat — body includes worker_id
- GET /v1/cdef/workers
- POST /v1/cdef/runs/{run_id}/schedule
- POST /v1/cdef/tasks/{task_id}/complete — body includes run_id, outputHash, and provenance
- POST /v1/cdef/tasks/{task_id}/cancel — body includes run_id

Existing nested route aliases remain supported for compatibility.

## Safety invariants

- Scheduler only produces assignments; it never dispatches, launches, shells out, or executes model output.
- Only bell-ghz, laplace-div, hfwbc-compress, gyroid-3d, vortex-loop, grant-exact, provenance-hash, pixel-render, verify, and inference.chat are allowlisted.
- Guardian denies malformed tasks, non-allowlisted operations, unmeasured energy claims, exec_as_command=true, unknown/non-ONLINE workers, and inference.chat without a model identifier.
- Workers become SUSPECT after 90 seconds and OFFLINE after 180 seconds without heartbeat. Heartbeat restores ONLINE; offline leases are released for Guardian review.
- Lease duration is 90 seconds. CommonJS reference-runtime retries are capped at 3 attempts by default (configurable in-process); the durable Python lifecycle applies its own persisted retry policy.
- Completion requires a matching SHA-256 outputHash, provenance emulated, simulated, analytical, or measured, and the assigned worker identity plus the exact unguessable lease capability.
- Every Guardian decision is persisted with plan/task identity, allowed/denied, reason, and timestamp.
- No energy measurement is inferred from a model result.
- No merge until PR #4 and PR #5 checks are green and reviewed.

## CommonJS reference runtime

The requested standalone CommonJS layer is also included under runtime/unified_hub/:

- cdef-worker-registry.cjs — JSONL-backed worker metadata registry and heartbeat liveness.
- cdef-scheduler.cjs — stable DAG ordering, allowlisted assignment proposals, lease expiry/retry, cancellation, and structured completion validation.
- cdef-guardian.cjs — fail-closed task policy and JSONL decision evidence.
- cdef-worker-runtime.test.cjs — dependency-free regression harness.

Run it from the repository root:

    node runtime/unified_hub/cdef-worker-runtime.test.cjs

A successful run ends with:

    CDEF Worker Runtime: ALL TESTS PASS

Important integration boundary: server.py remains the canonical Python/SQLite HTTP service. The CommonJS modules are a separately tested reference runtime; the Python server does not import or invoke them. The HTTP routes listed above are implemented by the Python runtime. Do not add subprocess execution to bridge the languages. Cross-language equivalence is not claimed until shared conformance fixtures prove it.

The CommonJS registry JSONL adapter is append-only but does not provide multi-process locking. The CommonJS scheduler's task/lease state is in-memory and does not claim restart recovery. The Python/SQLite lifecycle remains the durable HTTP implementation.
