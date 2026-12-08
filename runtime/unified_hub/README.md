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
- Optional bearer token via HF_HUB_TOKEN.
- No arbitrary task execution or worker dispatch is enabled. CDEF submissions are validated and persisted as plans only.

## Run on Windows PowerShell

From a checked-out copy of this repository:

    Set-Location .\runtime\unified_hub
    $env:HF_HUB_HOST = '127.0.0.1'
    $env:HF_HUB_PORT = '8765'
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
          domain = 'classical'
          operation = 'prepare'
          inputs = @{ value = 7 }
          dependencies = @()
          verification_profile = 'exact'
        },
        @{
          task_id = 'verify'
          domain = 'verification'
          operation = 'check'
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

## Existing endpoints

- GET /health — local service health; no secrets returned.
- GET /v1/connectors — connector registry.
- GET /v1/tasks — latest 100 legacy tasks.
- GET /v1/tasks/{id} — task and events.
- GET /v1/events?task_id={id} — event timeline.
- POST /v1/tasks — persist a legacy task as queued.
- POST /v1/tasks/{id}/resume — re-queue eligible interrupted tasks.
- POST /v1/tasks/{id}/cancel — record an explicit cancel event.

## Important limitations and security boundary

- Do not expose this service to the public internet. The starter refuses non-loopback bind addresses.
- The browser must not receive model/provider secrets. Browser clients should call a local authenticated bridge, not hosted model APIs directly.
- This is not yet a ChatGPT plugin or production OpenAPI service.
- Connector entries are metadata until their adapters are implemented and tested.
- Legacy tasks remain queued. CDEF plans are persisted but not scheduled or dispatched yet.
- Successful validation is not Guardian authorization, worker execution, or independent verification.
- Before enabling execution: implement a bounded worker lifecycle, capability allowlists, idempotency, cancellation, checkpoint recovery, Guardian approval, output verification, structured redaction, rate limiting, and security review.
