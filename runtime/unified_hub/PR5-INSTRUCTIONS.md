# CDEF Worker Runtime — PR #5

This change adds a CommonJS, standard-library-only reference runtime beside the existing Python Unified Hub. It registers workers, evaluates Guardian policy, sorts DAGs, proposes allowlisted assignments, tracks bounded leases, and accepts structured completion metadata. It does not spawn processes, run shell commands, load plugins, or execute model output.

## Branch and review rules

- PR #4 base branch: codex/cdef-contract-validation.
- PR #5 branch: codex/cdef-worker-registry-scheduler, stacked directly on PR #4.
- Keep both pull requests open and draft until their required Actions checks pass.
- Do not merge PR #4 or PR #5 as part of this change.
- Keep changes in runtime/unified_hub/. The existing PR #4 CDEF server and contracts live there; this repository does not currently have a UnifiedField/CDEF/ directory.

## Run the CommonJS runtime tests

From the repository root:

    node --test runtime/unified_hub/cdef-worker-runtime.test.cjs

Or from runtime/unified_hub:

    node --test cdef-worker-runtime.test.cjs

The test runner prints the exact success line only after every assertion succeeds:

    CDEF Worker Runtime: ALL TESTS PASS

## Runtime contracts

- Worker registration requires a valid worker_id and at least one capability. Domains are explicit; an empty domain list never matches a task.
- Worker liveness is ONLINE through 90 seconds, SUSPECT after 90 seconds, and OFFLINE after 180 seconds (strictly greater-than thresholds).
- The JSONL registry persists worker state snapshots. It is an append-only adapter, not SQLite; callers use register, heartbeat, findCapable and list.
- Scheduler ordering uses stable Kahn topological sorting. Cycles raise DAG_CYCLE.
- Only the ten Guardian-allowlisted operations can become READY.
- Dependencies must be completed before downstream work becomes READY; blocked or cancelled dependencies propagate UPSTREAM_BLOCKED.
- Guardian approval is required before a lease is issued. Every decision records plan_id, task_id, allowed, reason and timestamp.
- Assignment candidates are sorted by worker_id. Repeated scheduling preserves an active lease for the same task_id.
- Leases last 90 seconds. Expiry or an offline worker releases the lease; retry increments attempt.
- Completion requires a 64-character SHA-256 outputHash and provenance in emulated, simulated, analytical or measured.
- The scheduler returns structured state only. It has no arbitrary execution interface.

## HTTP integration boundary

The PR #4 HTTP server is Python, while these new runtime modules are CommonJS. Python does not import .cjs directly. The existing Python PR #5 branch already contains its own Python worker-registry, Guardian, lifecycle and route implementation. These CommonJS modules are independently testable reference behavior; they are not silently invoked by the Python server. Do not add a subprocess bridge or claim cross-language parity without dedicated conformance tests.

The Python server retains its loopback/bearer-token authorization. Browser clients must not receive provider credentials. Model output remains data and never becomes a command.

## Evidence and limitations

- CI results apply only to the exact commit tested by the workflow run.
- JSONL append operations do not provide multi-process locking or SQLite transaction semantics.
- Scheduler state and leases are in-memory in this CommonJS reference implementation; restart recovery is not claimed.
- A measured provenance label is caller-supplied metadata, not proof of calibration or physical measurement.
- No energy, speedup, physical quantum result or successful worker execution is inferred from scheduling.
