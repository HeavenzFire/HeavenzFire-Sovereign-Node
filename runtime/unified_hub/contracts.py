"""Versioned, deterministic contracts for the Cross-Domain Execution Fabric.

This module validates a proposed DAG and computes a canonical input digest.
It deliberately does not dispatch work, authorize side effects, or claim that
any worker ran. Those responsibilities remain in the execution/Guardian layer.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

SCHEMA_VERSION = "1.0.0"
MAX_REQUEST_BYTES = 1_048_576
MAX_TASKS = 256
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


class ContractError(ValueError):
    """Raised when an execution request violates the CDEF contract."""

    def __init__(self, message: str, code: str = "INVALID_CONTRACT"):
        super().__init__(message)
        self.code = code


def canonical_json(value: Any) -> bytes:
    """Serialize JSON data deterministically; reject NaN and non-JSON values."""
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ContractError(f"payload is not canonical JSON: {exc}") from exc


def sha256_json(value: Any) -> str:
    """Return a SHA-256 digest of canonical JSON bytes."""
    return hashlib.sha256(canonical_json(value)).hexdigest()


def _required_text(obj: dict[str, Any], key: str, *, maximum: int = 512) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ContractError(f"{key} must be a non-empty string of at most {maximum} characters")
    return value.strip()


def _validate_id(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ContractError(f"{field} must be a 1..128 character identifier")
    return value


def _topological_order(tasks: list[dict[str, Any]]) -> list[str]:
    """Stable Kahn topological sort; reject missing dependencies and cycles."""
    by_id = {task["task_id"]: task for task in tasks}
    indegree = {task_id: 0 for task_id in by_id}
    dependents = {task_id: [] for task_id in by_id}

    for task in tasks:
        task_id = task["task_id"]
        for dependency in task["dependencies"]:
            if dependency not in by_id:
                raise ContractError(
                    f"task {task_id!r} depends on unknown task {dependency!r}"
                )
            if dependency == task_id:
                raise ContractError(f"task {task_id!r} cannot depend on itself")
            indegree[task_id] += 1
            dependents[dependency].append(task_id)

    ready = sorted(task_id for task_id, degree in indegree.items() if degree == 0)
    ordered: list[str] = []
    while ready:
        current = ready.pop(0)
        ordered.append(current)
        for child in sorted(dependents[current]):
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)
                ready.sort()

    if len(ordered) != len(tasks):
        cyclic = sorted(task_id for task_id, degree in indegree.items() if degree > 0)
        raise ContractError(f"DAG_CYCLE: dependency cycle detected involving: {', '.join(cyclic)}", code="DAG_CYCLE")
    return ordered


def validate_execution_request(request: Any) -> dict[str, Any]:
    """Validate a CDEF request and return its digest plus stable task order.

    Required top-level fields:
      schema_version, run_id, objective, tasks
    Required task fields:
      task_id, domain, operation, inputs, dependencies, verification_profile

    Unknown fields are retained for forward-compatible metadata. No code is
    executed and no authorization is implied by successful validation.
    """
    if not isinstance(request, dict):
        raise ContractError("request must be a JSON object")

    raw = canonical_json(request)
    if len(raw) > MAX_REQUEST_BYTES:
        raise ContractError(f"request exceeds {MAX_REQUEST_BYTES} bytes")

    if request.get("schema_version") != SCHEMA_VERSION:
        raise ContractError(f"schema_version must be {SCHEMA_VERSION!r}")

    _validate_id(request.get("run_id"), "run_id")
    _required_text(request, "objective", maximum=4000)

    tasks = request.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        raise ContractError("tasks must be a non-empty array")
    if len(tasks) > MAX_TASKS:
        raise ContractError(f"tasks cannot exceed {MAX_TASKS} entries")

    seen: set[str] = set()
    for index, task in enumerate(tasks):
        prefix = f"tasks[{index}]"
        if not isinstance(task, dict):
            raise ContractError(f"{prefix} must be an object")
        task_id = _validate_id(task.get("task_id"), f"{prefix}.task_id")
        if task_id in seen:
            raise ContractError(f"duplicate task_id: {task_id!r}")
        seen.add(task_id)
        _required_text(task, "domain")
        _required_text(task, "operation")
        _required_text(task, "verification_profile")
        if not isinstance(task.get("inputs"), dict):
            raise ContractError(f"{prefix}.inputs must be an object")
        dependencies = task.get("dependencies")
        if not isinstance(dependencies, list):
            raise ContractError(f"{prefix}.dependencies must be an array")
        if any(not isinstance(dep, str) for dep in dependencies):
            raise ContractError(f"{prefix}.dependencies entries must be strings")
        if len(dependencies) != len(set(dependencies)):
            raise ContractError(f"{prefix}.dependencies cannot contain duplicates")

    order = _topological_order(tasks)
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": request["run_id"],
        "input_hash": hashlib.sha256(raw).hexdigest(),
        "task_count": len(tasks),
        "topological_order": order,
        "validation": "passed",
        "execution_enabled": False,
    }
