# CDEF Lifecycle Conformance Contract v1 (proposed)

Status: specification only. This document defines the next parity target; it does not claim that the CommonJS JSONL runtime and Python/SQLite control plane currently implement equivalent lifecycle behavior.

## 1. Authority and time

1. The Python/SQLite control plane is the sole authority for lease issuance, renewal, expiry, completion acceptance, and terminal state transitions.
2. A worker or CommonJS reference runtime MUST NOT decide expiry from its own host clock. Every authoritative lifecycle operation receives or obtains `authority_now_ms` from the control plane inside the same serialized transaction that reads and changes the task.
3. Persist `issued_at_ms` and `expires_at_ms` as integer UTC epoch milliseconds, plus a monotonically increasing `lease_generation`. The control-plane clock is the source of these timestamps. SQLite is the durable store, not a monotonic clock.
4. The control-plane host MUST monitor clock synchronization and large wall-clock jumps. If clock health is unknown or a discontinuity exceeds the configured tolerance, lease mutations fail closed until clock health is restored. A process-local monotonic clock may detect elapsed-time anomalies while the process is alive, but MUST NOT be treated as a durable cross-process timestamp.
5. All comparisons use the same boundary: a lease is valid only while `authority_now_ms < expires_at_ms`; at equality it is expired.

## 2. Lease identity and capability

A lease record MUST bind all of the following:

- `run_id`, `task_id`, `worker_id`
- `lease_generation` (strictly increasing for each new lease on that task)
- `attempt`
- `issued_at_ms`, `expires_at_ms`
- `token_hash` (SHA-256 of the opaque random capability)

The raw lease capability is returned once to the claiming worker and MUST NOT be persisted in SQLite, JSONL, logs, audit events, test snapshots, or API error messages. Compare the presented token's digest to the stored digest using a constant-time comparison. A completion is authorized only when run, task, worker, generation, and token all match the currently active lease.

## 3. Single-winner completion/expiry arbitration

Completion and expiry are mutually exclusive terminal transitions for one lease generation.

- Completion transaction first: if the lease is still valid at the control-plane transaction's authoritative timestamp, validate the result and atomically transition the task to `RESULT_SUBMITTED` (or the runtime's equivalent pre-verification state), invalidate the lease, and append the audit event. A later expiry sweep MUST NOT overwrite this state.
- Expiry transaction first: if the deadline has been reached, atomically transition the lease to expired, invalidate its token, increment/release capacity as appropriate, and record the retry or terminal-failure decision. A later completion for that generation MUST be rejected as `LEASE_EXPIRED` or `STALE_LEASE`.
- If completion and expiry race, the SQLite write transaction / serialized state transition determines the winner. There is no unconditional `COMPLETED > EXPIRED` priority; the first valid committed transition wins.
- Every mutation MUST include a compare-and-swap condition on the active lease generation and expected task state. A stale worker heartbeat or expiry sweep MUST NOT release a newer lease.
- Repeated identical completion submissions with the same idempotency key and same canonical result return the original accepted response. Reusing the key with different output, provenance, worker, or lease generation is rejected.

## 4. Result hash and provenance

1. Define one canonical JSON encoding shared by Python and JavaScript: UTF-8, deterministic object-key ordering, no insignificant whitespace, explicit rejection of non-finite numbers, and one documented number/string normalization policy.
2. Compute SHA-256 over the canonical output bytes. The control plane MUST recompute the digest; a caller-provided `outputHash` is a claim to verify, not evidence by itself.
3. The accepted provenance vocabulary is exactly `emulated`, `simulated`, `analytical`, and `measured`. Unknown labels fail closed.
4. `measured` requires structured value, unit, instrument/source identifier, calibration reference, acquisition timestamp, and uncertainty metadata when applicable. These fields improve traceability but do not independently authenticate an instrument or prove physical measurement.
5. Preserve the submitted canonical bytes or a retrievable immutable content reference, the verified digest, provenance fields, worker identity, lease generation, and verifier decision in the audit trail.

## 5. Persistence and migration

- SQLite remains authoritative for the HTTP service. JSONL remains the CommonJS reference runtime's persistence format until a deliberate integration design replaces it.
- Do not implement asynchronous bidirectional SQLite-to-JSONL replication as an implicit side effect. If a mirror is introduced, it MUST be explicitly versioned and treated as a projection, never as a second authority.
- Each persisted record carries `schema_version`, `event_id`, `run_id`, `task_id`, and an ordered `aggregate_version` or equivalent sequence.
- JSONL replay MUST accept documented legacy records through explicit migrations, defaulting only fields whose historical semantics are unambiguous. Unknown future schema versions, duplicate event IDs with conflicting payloads, sequence gaps, malformed records, or invalid hash-chain links MUST stop replay or quarantine the affected stream; they MUST NOT silently reset state.
- A migration MUST preserve the original event bytes or a verified backup and MUST be tested against fixtures for every supported prior schema version.
- The control plane's audit-chain head should be exported to an independent trusted checkpoint store. A JSONL mirror can verify consistency against that anchored head, but cannot establish freshness or detect an unanchored tail truncation by itself.

## 6. Required shared conformance vectors

Before claiming lifecycle parity, both runtimes MUST consume the same fixture vectors for:

1. Lease issued, active just before deadline, expired exactly at deadline, and expired just after deadline.
2. Correct worker/token/generation accepted; wrong worker, token, run, task, and stale generation rejected.
3. Completion wins when its transaction commits before expiry; expiry wins when committed first.
4. Duplicate identical completion is idempotent; conflicting idempotency-key reuse is rejected.
5. Expiry sweep racing with heartbeat or a replacement lease cannot clear the newer lease.
6. Retry increments exactly once per expired generation and respects the configured attempt ceiling.
7. Canonical output hashing agrees byte-for-byte across runtimes, including nested objects, Unicode, numeric edge cases, and rejected non-finite values.
8. Provenance allowlist and measured-evidence schema validation.
9. JSONL replay and migration preserve lease generation, token hash, event order, and audit-chain continuity without exposing raw tokens.
10. Audit-chain verification succeeds for intact data and fails for edits, reordering, internal deletion, and tail truncation when an external head is supplied.

## 7. Implementation order and current boundary

1. Add the shared canonicalization and lifecycle fixture format.
2. Implement and test the authoritative SQLite transaction semantics first.
3. Implement the CommonJS adapter against explicit authority timestamps and compare-and-swap generations; keep it non-dispatching.
4. Add JSONL schema-version migration and replay-failure tests.
5. Run both conformance suites and the full repository CI.
6. Only then consider a read-only projection or event-feed from SQLite to CommonJS. Do not introduce dual writes or claim runtime synchronization before consistency, replay, and failure-recovery tests exist.

Current known boundary: Python/SQLite provides the HTTP lifecycle implementation; the CommonJS registry/scheduler is a separate reference runtime with JSONL worker-registry persistence and in-memory task leases. They are not currently a synchronized distributed state machine. No arbitrary worker execution or dispatch is authorized by this specification.
