# HeavenzFire Unified Hub — local-first runtime

This directory contains the local control plane and the first Cross-Domain Execution Fabric (CDEF) integration slice.

## Current capability

- Python standard library only for the HTTP service and SQLite ledger.
- Loopback-only HTTP listener by default (127.0.0.1:8765).
- Durable SQLite task and event ledger (WAL + FULL synchronous commits).
- Legacy task enqueue, inspect, list, event history, explicit cancel, and checkpoint-preserving resume request.
- CDEF v1.0.0 request validation with canonical JSON SHA-256 input hashing.
- Deterministic topological ordering and rejection of duplicate task IDs, duplicate dependencies, unknown dependencies, self-dependencies, and dependency cycles.
- Persisted CDEF plan records with list/detail endpoints.
- SQLite-backed worker capability registry with ONLINE/SUSPECT/OFFLINE heartbeat states, explicit recovery, and offline lease release.
- Deterministic capability matching and persisted proposals; only allowlisted operations are eligible, Guardian decisions are fail-closed, and blocked dependencies cascade.
- Guardian-gated task lifecycle with live-worker checks, 90-second leases, three-attempt retry ceiling, SHA-256-checked outputs with explicit provenance, independent verification, cancellation, and per-run hash-chained audit events.
- Contract-bound inference routing for local Ollama or configured OpenAI models; model output remains inert text with SHA-256 integrity metadata.
- Independent replay verification binds the second worker's result to the exact task input fingerprint and compares canonical output hashes before completion.
- Optional bearer token via HF_HUB_TOKEN.
- Tokenless loopback mode validates the configured HF_HUB_ORIGIN against both the request Origin (when present) and Host authority; set HF_HUB_ORIGIN when changing the Hub host or port.
- No arbitrary task execution or worker dispatch is enabled. Workers claim only Guardian-approved assignments and submit bounded structured results; a separate verifier must attest before a task becomes completed.

## Run on Windows PowerShell

From a checked-out copy of this repository:

    Set-Location .\runtime\unified_hub
    $env:HF_HUB_HOST = '127.0.0.1'
    $env:HF_HUB_PORT = '8765'
    $env:HF_HUB_ORIGIN = 'http://127.0.0.1:8765'
    # Optional for local development; if set, clients must send Authorization: Bearer <token>.
    # Do not commit the token or place it in prompts.
    $env:HF_HUB_TOKEN = [guid]::NewGuid().ToString('N')
    python .\server.py

In a second PowerShell window:

    $token = 'PASTE_THE_TOKEN_FROM_THE_SERVER_WINDOW'
    $headers = @{ Authorization = "Bearer $token" }
    Invoke-RestMethod -Method Get -Uri 'http://127.0.0.1:8765/health'
    Invoke-RestMethod -Method Get -Uri 'http://127.0.0.1:8765/v1/connectors' -Headers $headers

## Submit a CDEF plan

    $plan = @{
      schema_version = '1.0.0'
      run_id = 'demo-run-001'
      objective = 'Run a validated dependency plan'
      tasks = @(
        @{
          task_id = 'prepare'
          domain = 'quantum'
          operation = 'bell-ghz'
          inputs = @{ value = 7 }
          dependencies = @()
          verification_profile = 'exact'
        },
        @{
          task_id = 'verify'
          domain = 'verification'
          operation = 'verify'
          inputs = @{}
          dependencies = @('prepare')
          verification_profile = 'independent'
        }
      )
    }
    $created = Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8765/v1/cdef/runs' -Headers $headers -ContentType 'application/json' -Body ($plan | ConvertTo-Json -Depth 20)
    $created
    Invoke-RestMethod -Method Get -Uri 'http://127.0.0.1:8765/v1/cdef/runs' -Headers $headers
    Invoke-RestMethod -Method Get -Uri ("http://127.0.0.1:8765/v1/cdef/runs/" + $created.run_id) -Headers $headers

## CDEF endpoints

- POST /v1/cdef/runs — validate and persist a CDEF plan.
- GET /v1/cdef/runs — list the latest 100 plans.
- GET /v1/cdef/runs/{run_id} — retrieve the plan and its validated metadata.
- POST /v1/cdef/workers/register (and compatibility alias POST /v1/cdef/workers) — register or update a worker's declared capabilities.
- GET /v1/cdef/workers — list workers and heartbeat freshness.
- POST /v1/cdef/workers/heartbeat with `worker_id` in the JSON body (and compatibility alias POST /v1/cdef/workers/{worker_id}/heartbeat) — refresh a registered worker heartbeat.
- POST /v1/cdef/runs/{run_id}/schedule — create and persist a non-executing schedule proposal.
- GET /v1/cdef/runs/{run_id}/schedule — retrieve the persisted proposal.

## Cross-runtime conformance contract

The shared fixture `cdef-conformance-v1.json` is the common input contract for the Python and CommonJS reference runtimes. Both test suites consume the same vectors for:

- Worker capability matching, required capabilities, deterministic worker ordering, shared worker-capacity validation, and a shared scheduling invariant that prevents assignments from exceeding declared capacity.
- Heartbeat liveness boundaries at 90 and 180 seconds (strictly greater-than transitions).
- Guardian allow/deny decisions for allowlist enforcement, command-promotion denial, energy-claim evidence, inference model requirements, and offline workers.
- Stable DAG ordering and cycle rejection.

Run both sides from the repository root:

    python -m unittest discover -s runtime/unified_hub -p 'test_cdef_conformance.py' -v
    node runtime/unified_hub/cdef-conformance.test.cjs

These tests establish parity only for the behaviors represented by the shared fixture. They do not establish full runtime equivalence: Python uses SQLite-backed persistence and Guardian lifecycle transitions, while the CommonJS modules remain an in-memory/JSONL reference runtime. Lease ownership, expiry, retries, completion, verification, persistence recovery, and HTTP behavior still require additional shared vectors before claiming full conformance. The shared capacity vector checks the maximum number of task assignments per worker; the CommonJS runtime additionally reserves active leases and releases capacity on completion. Python's scheduler produces proposals rather than leased assignments, so lease-reservation behavior is not yet a shared cross-runtime contract. No execution or worker dispatch is enabled by this test suite.

## Worker registry and schedule proposals

Register a worker using the same local bearer-token boundary as the rest of the API. A worker only advertises capabilities; registration does not start a process or grant the worker access to the host.

```powershell
$workers = @(
  @{
    worker_id = 'local-quantum-1'
    capabilities = @(@{ domain = 'quantum'; operations = @('bell-ghz') })
    max_concurrency = 1
    metadata = @{ runtime = 'local-test' }
  },
  @{
    worker_id = 'local-verifier-1'
    capabilities = @(@{ domain = 'verification'; operations = @('verify') })
    max_concurrency = 1
    metadata = @{ runtime = 'local-test' }
  }
)
foreach ($worker in $workers) {
  Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8765/v1/cdef/workers/register' -Headers $headers -ContentType 'application/json' -Body ($worker | ConvertTo-Json -Depth 10)
}
Invoke-RestMethod -Method Get -Uri 'http://127.0.0.1:8765/v1/cdef/workers' -Headers $headers
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8765/v1/cdef/workers/heartbeat' -Headers $headers -ContentType 'application/json' -Body '{"worker_id":"local-quantum-1"}'
```

After registering workers and persisting a CDEF plan, request a schedule proposal:

```powershell
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8765/v1/cdef/runs/demo-run-001/schedule' -Headers $headers -ContentType 'application/json' -Body '{}'
Invoke-RestMethod -Method Get -Uri 'http://127.0.0.1:8765/v1/cdef/runs/demo-run-001/schedule' -Headers $headers
```

The planner matches exact domain/operation capabilities, respects each worker's advertised concurrency limit, excludes SUSPECT/OFFLINE workers, and uses deterministic task/worker ordering. Workers become SUSPECT after 90 seconds without a heartbeat and OFFLINE after 180 seconds; a heartbeat restores ONLINE and resets missed-heartbeat state. OFFLINE transitions release leases and return affected tasks to Guardian review. Only these operations are schedulable: `bell-ghz`, `laplace-div`, `hfwbc-compress`, `gyroid-3d`, `vortex-loop`, `grant-exact`, `provenance-hash`, `pixel-render`, `verify`, and `inference.chat`. All schedule assignments pass Guardian policy before becoming READY. Dependency tasks remain PENDING until prerequisites complete; BLOCKED/CANCELLED dependencies cascade as `UPSTREAM_BLOCKED`. Proposals are not dispatch: no worker is contacted, no process is started, and no command is executed.

## Guardian-gated task lifecycle

A schedule proposal initializes task runtime records. A matched task starts in `awaiting_guardian`; blocked or unassigned tasks remain blocked until the plan or worker registry changes. The lifecycle API is explicit and
auditable:

- POST /v1/cdef/runs/{run_id}/tasks/{task_id}/authorize — require a non-empty Guardian actor and reason.
- POST /v1/cdef/runs/{run_id}/tasks/{task_id}/claim — issue a 90-second lease only to the assigned worker with a heartbeat fresher than 90 seconds.
- POST /v1/cdef/runs/{run_id}/tasks/{task_id}/complete (and POST /v1/cdef/tasks/{task_id}/complete with `run_id` in the body) — accept a strict JSON object up to 64 KiB using the lease token, idempotency key, matching `outputHash`, and provenance `emulated`, `simulated`, `analytical`, or `measured`.
- POST /v1/cdef/runs/{run_id}/tasks/{task_id}/verify — require a distinct ONLINE verifier with verification and task-specific capabilities, an exact task-input fingerprint, and a second structured output.
- POST /v1/cdef/runs/{run_id}/tasks/{task_id}/cancel (and POST /v1/cdef/tasks/{task_id}/cancel with `run_id` in the body) — cancel a non-terminal task and invalidate any active lease.
- GET /v1/cdef/runs/{run_id}/runtime — inspect task states and the run's audit chain.

A task is marked `completed` only after independent verification passes. The verifier must be a different registered ONLINE worker with a fresh heartbeat and an explicit `verification.verify` capability. Guardian policy decisions are bound to the exact worker ID; if scheduling changes that assignment, the previous approval is cleared and must be granted again. Result submission must include a canonical-output SHA-256 `outputHash` and a provenance label (`emulated`, `simulated`, `analytical`, or `measured`); mismatched hashes and unknown provenance labels are rejected. The `measured` label additionally requires a structured measured value and unit, but is not itself proof of instrument authenticity. A dependent task cannot be claimed until every dependency is completed. Expired leases are invalid at the exact deadline (`now >= expires_at`), can be reclaimed up to three total attempts, and exhaustion marks the task failed while cascading unstarted descendants to `upstream_blocked`. Lease tokens
are random, returned once, and stored only as SHA-256 hashes. Claims run under a SQLite
immediate write transaction, re-check Guardian policy and current worker capabilities,
and enforce max_concurrency across all runs. Identical result retries are idempotent;
reusing a key with different output or provenance is rejected.

The audit log is hash-chained per run and runtime snapshots include `audit_chain_valid`, which recomputes the chain and detects edits, internal deletion, and reordering. The `audit_head()` helper exports the current head for storage in an independent trusted system; `verify_audit_chain(con, run_id, expected_head=...)` detects tail truncation when compared with that externally retained checkpoint. Verification without an external checkpoint cannot prove that the tail was not deleted, so the default snapshot remains tamper-evident rather than immutable storage.
Guardian decisions are persisted against the exact worker ID and rechecked at claim time; a changed worker assignment invalidates prior approval. Guardian also applies a fail-closed operation allowlist, rejects model-output-to-command promotion, and requires measured evidence for energy claims. Worker IDs are registry identifiers, not cryptographically authenticated device identities. The human approval actor remains a caller-supplied API label, not yet a cryptographically authenticated identity or multi-party policy engine.

**Execution boundary:** the lease authorizes structured result submission only.
This milestone does not start worker processes, invoke PowerShell/shell, run browser
actions, or interpret model output as commands. `execution_enabled` remains false.
A real worker adapter, cryptographic Guardian identity, policy evaluation, external
audit anchoring, and security review are still required before side-effecting execution.

## Reproducible scheduler scale benchmark

From the repository root, run the non-executing CommonJS planning benchmark:

```powershell
node .\bench\cdef-scaling.bench.cjs
```

The default workload measures 100, 500, and 1,000 independent tasks over a deterministic worker pool (maximum 64 concurrent assignments per worker), with one warm-up and five measured repetitions per size. It reports median and p95 planning latency, median tasks/second, worker count, maximum observed worker load, runtime/platform metadata, and invariant checks. It exits non-zero if tasks are dropped, assignment order changes, or any worker exceeds declared capacity.

Optional workload controls:

```powershell
$env:CDEF_BENCH_SIZES = '100,500,1000,2000'
$env:CDEF_BENCH_REPEATS = '7'
node .\bench\cdef-scaling.bench.cjs
```

This measures scheduler proposal construction only. It does not measure Python/SQLite HTTP latency, worker execution, end-to-end throughput, energy use, or production concurrency. Results are environment-specific; compare runs on the same machine/runtime and retain the JSON output with the commit SHA. Do not describe tasks/second as completed work or claim a speedup without a measured baseline.

## Independent replay verification (PR #7)

A submitted result now remains `awaiting_verification` until a second, distinct ONLINE worker submits an independent replay result. The verifier must advertise both `verification.verify` and the exact task domain/operation capability; sharing only the generic verification capability is insufficient. The verification service:

- Recomputes the persisted primary output's canonical SHA-256 before trusting it.
- Binds the replay to a SHA-256 fingerprint of the exact task domain, operation, and inputs.
- Canonicalizes the verifier's second output and compares its SHA-256 with the primary output hash.
- Records both hashes, the input fingerprint, verifier identity, method, and decision in the per-run audit chain.
- Marks the task `completed` only on an exact replay match. A mismatch marks it `failed` and blocks unstarted dependents.
- Fails closed for operations without an explicit replay policy. The policy currently covers the bounded CDEF operation allowlist; new operations must be added deliberately.

The verification request is sent to the existing route:

```json
{
  "verifier_id": "independent-worker",
  "replay_input_hash": "<sha256 of canonical {domain, operation, inputs}>",
  "replay_output": {"result": "second independently computed result"}
}
```

POST this body to `/v1/cdef/runs/{run_id}/tasks/{task_id}/verify`. The service compares the second output with the persisted first output; callers can calculate the input fingerprint with `verification_service.task_input_fingerprint(task)`. The verifier is responsible for independently re-running the task using the exact plan inputs before submitting its result. This remains a control-plane protocol: the Hub does not launch or dispatch the verifier, execute task code, or infer that a replay actually occurred merely because a worker submitted a payload. Worker identity is registry-level, not cryptographic attestation.

A matching replay establishes exact-output reproducibility for the supplied input fingerprint. It does not establish factual truth, correctness of the underlying algorithm, trusted hardware execution, or physical measurement authenticity. Nondeterministic operations such as model inference may legitimately produce a mismatch; such a task does not become completed under this exact-match policy.

A task is marked `completed` only after independent verification passes. The verifier must be a different registered ONLINE worker with a fresh heartbeat and an explicit `verification.verify` capability. Guardian policy decisions are bound to the exact worker ID; if scheduling changes that assignment, the previous approval is cleared and must be granted again. Result submission must include a canonical-output SHA-256 `outputHash` and a provenance label (`emulated`, `simulated`, `analytical`, or `measured`); mismatched hashes and unknown provenance labels are rejected. The `measured` label additionally requires a structured measured value and unit, but is not itself proof of instrument authenticity. A dependent task cannot be claimed until every dependency is completed. Expired leases can be
reclaimed up to three total attempts; exhaustion marks the task failed. Lease tokens
are random, returned once, and stored only as SHA-256 hashes. Claims run under a SQLite
immediate write transaction, re-check Guardian policy and current worker capabilities,
and enforce max_concurrency across all runs. Identical result retries are idempotent;
reusing a key with different output or provenance is rejected.

The audit log is hash-chained per run and runtime snapshots include `audit_chain_valid`, which recomputes the chain and detects edits, internal deletion, and reordering. Tail truncation cannot be proven without an external anchor, so this is tamper-evident rather than immutable storage.
Guardian decisions are persisted against the exact worker ID and rechecked at claim time; a changed worker assignment invalidates prior approval. Guardian also applies a fail-closed operation allowlist, rejects model-output-to-command promotion, and requires measured evidence for energy claims. Worker IDs are registry identifiers, not cryptographically authenticated device identities. The human approval actor remains a caller-supplied API label, not yet a cryptographically authenticated identity or multi-party policy engine.

**Execution boundary:** the lease authorizes structured result submission only.
This milestone does not start worker processes, invoke PowerShell/shell, run browser
actions, or interpret model output as commands. `execution_enabled` remains false.
A real worker adapter, cryptographic Guardian identity, policy evaluation, external
audit anchoring, and security review are still required before side-effecting execution.

## Existing endpoints

- GET /health — local service health; no secrets returned.
- GET /v1/connectors — connector registry.
- GET /v1/tasks — latest 100 legacy tasks.
- GET /v1/tasks/{id} — task and events.
- GET /v1/events?task_id={id} — event timeline.
- POST /v1/tasks — persist a legacy task as queued.
- POST /v1/tasks/{id}/resume — re-queue eligible interrupted tasks.
- POST /v1/tasks/{id}/cancel — record an explicit cancel event.

## Tampermonkey local browser bridge

The optional userscript lives at
`tampermonkey/heavenzfire-local-browser-bridge.user.js`.

1. Install Tampermonkey in the browser and create a new userscript.
2. Copy the repository userscript into the editor and save it.
3. Start the Unified Hub on `127.0.0.1:8765`.
4. On a page you control, highlight only the passage you intend to save.
5. Open the Tampermonkey menu and choose **HeavenzFire: Capture highlighted text** or **HeavenzFire: Capture as draft task**.
6. Confirm the preview. The bridge sends the selected text, page title, and page origin (scheme and host) to the local API.
7. For the draft-task command, confirm a second time to create an inert, approval-required task in the local ledger. The captured passage is explicitly labelled untrusted source material.
8. Choose **HeavenzFire: Analyze latest capture with local Ollama** to review the newest saved passage. The menu checks local Ollama's installed models, asks for confirmation, lets you choose a model and analysis question, then displays the returned text. This analysis does not create a task.
9. Inspect saved records with `GET /v1/browser/captures` and task drafts with `GET /v1/tasks`.

The bridge is opt-in and passive until a menu command is selected. It does not scrape whole pages, read form fields, monitor browsing, inject page scripts, click controls, or execute model output. A separate confirmation is required to promote a capture into a local task draft; repeat promotions return the same task. It sends only the source origin (scheme and host), discarding the path, query, and fragment, limits selected text to 8,192 characters, and requires a confirmation dialog before each capture. It uses Tampermonkey's privileged `GM_xmlhttpRequest` to reach loopback without enabling permissive CORS on the Hub. Optional bearer tokens are stored in Tampermonkey's extension storage, not in page JavaScript or the repository.

- POST /v1/browser/captures — store a user-confirmed selected-text capture with canonical SHA-256 digest; only the source origin is retained; path, query, and fragment are stripped at the API boundary.
- GET /v1/browser/captures — list the latest 50 local captures.
- POST /v1/browser/captures/{capture_id}/task — idempotently promote a saved capture to a queued, approval-required local task draft. The draft is inert; no worker runs.
- POST /v1/browser/captures/{capture_id}/cdef — create a validated one-task CDEF inference plan from the saved capture. The request must provide a run_id, provider, model, objective, and question. The plan records the capture ID and SHA-256, labels page text as untrusted source material, and remains unscheduled; no worker is contacted or inference executed.
- POST /v1/browser/captures/{capture_id}/analyze — analyze a saved capture with a named local Ollama model. JSON body: `{"model":"qwen2.5:0.5b","question":"Summarize the key claims."}`; question is optional. The route sends only the stored title, selected text, and origin to loopback Ollama, labels the passage as untrusted in the system message, returns text plus the capture digest, and does not persist model output or create a task.

This is a browser-to-local-ledger and local-analysis bridge, not a remote browser-control or arbitrary execution agent. Captures are stored locally in SQLite. The analysis route calls only the loopback Ollama adapter; it does not call a hosted model provider.

## Important limitations and security boundary

- Do not expose this service to the public internet. The starter refuses non-loopback bind addresses.
- The browser must not receive model/provider secrets. Browser clients should call a local authenticated bridge, not hosted model APIs directly.
- This is not yet a ChatGPT plugin or production OpenAPI service.
- Connector entries are metadata until their adapters are implemented and tested.
- Legacy tasks remain queued. The CDEF lifecycle now supports approvals, leases, structured result intake, independent verification, cancellation, and audit events, but it still does not launch workers or execute commands.
- Guardian actor values are caller-supplied labels in this milestone; they are not yet authenticated identities. Hash-chained audit records are tamper-evident, not externally immutable.
- Before enabling side-effecting execution: add authenticated worker identity, a real isolated worker adapter, policy enforcement, output redaction, rate limiting, external audit anchoring, and security review.

## Guardian and result integrity

The Guardian policy is fail-closed and records every scheduling decision in SQLite with `plan_id`, `task_id`, `worker_id`, `allowed`, `reason`, and `timestamp`. The scheduler does not mark a task READY unless the operation is allowlisted, the worker is known and ONLINE, and Guardian policy allows it. The allowlist is intentionally narrow and must be changed through reviewed code and tests.

Result completion requires the caller-supplied `outputHash` to equal the SHA-256 digest of canonical JSON output. It also requires one explicit provenance value: `emulated`, `simulated`, `analytical`, or `measured`. Reusing an idempotency key with different output is rejected. These provenance labels classify submitted evidence; they do not independently prove that a physical measurement occurred.

## Contract-bound inference routing and result checks

The unified inference endpoint accepts exactly the `inference.chat` operation and routes to either the local Ollama adapter or the configured OpenAI API adapter. The provider is explicit and the model identifier is mandatory at `data.model`; credentials remain in the Hub process environment and are never accepted from browser/request JSON.

```json
{
  "operation": "inference.chat",
  "provider": "ollama",
  "data": {
    "model": "qwen2.5:0.5b",
    "messages": [{"role": "user", "content": "Summarize this text."}]
  }
}
```

POST to `/v1/uim/inference/chat`. Set `provider` to `openai` to use the hosted OpenAI adapter; its API key must be configured as `OPENAI_API_KEY` on the Hub process and its model must be API-accessible. No key is accepted from the caller. Model output is returned as inert text with an SHA-256 digest; it is never interpreted as a command or tool call.

POST to `/v1/uim/inference/results/verify` using the same `operation`, `provider`, and `data.model`. In `data.mode = "hash"`, supply `data.output` and `data.expected_output_sha256` to independently recompute the output digest. In `data.mode = "replay"`, supply the original `data.messages` and expected digest; the selected provider is called again and the new output digest is compared.

Verification scope is deliberately narrow:
- `byte_integrity_only` confirms that the supplied output bytes match the expected SHA-256 digest; it does not establish who produced the output or whether it is true.
- `reproducibility_only` reports whether a replay produced the same output bytes. Model sampling, provider changes, and nondeterminism can produce a mismatch even for a valid original response.
- Neither check is an independent factual adjudication or proof of physical results. No worker is dispatched and `execution_enabled` remains false.
