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
- Lease duration is 90 seconds. Retry attempts are bounded.
- Completion requires a matching SHA-256 outputHash and provenance emulated, simulated, analytical, or measured.
- Every Guardian decision is persisted with plan/task identity, allowed/denied, reason, and timestamp.
- No energy measurement is inferred from a model result.
- No merge until PR #4 and PR #5 checks are green and reviewed.
