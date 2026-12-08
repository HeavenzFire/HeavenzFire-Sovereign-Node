"""Independent replay verification for CDEF task results.

The service compares a second worker's replay output against the persisted
primary output. It never launches workers or executes task inputs itself.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

MAX_OUTPUT_BYTES = 65536
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")

# Only the current bounded computational allowlist is replay-eligible.
# New operations fail closed until explicitly classified here.
REPLAYABLE_OPERATIONS = frozenset({
    "bell-ghz", "laplace-div", "hfwbc-compress", "gyroid-3d",
    "vortex-loop", "grant-exact", "provenance-hash", "pixel-render",
    "inference.chat", "verify",
})


class VerificationError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def canonical_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise VerificationError("INVALID_REPLAY_OUTPUT", f"Replay output must be strict JSON: {exc}") from exc


def task_input_fingerprint(task: dict[str, Any]) -> str:
    """Bind a replay to the exact domain, operation, and inputs in the plan."""
    material = {
        "domain": task.get("domain"),
        "operation": task.get("operation"),
        "inputs": task.get("inputs"),
    }
    encoded = canonical_json(material).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def verify_replay(
    task: dict[str, Any],
    original_output_json: str,
    original_output_hash: str,
    replay_input_hash: str,
    replay_output: Any,
) -> dict[str, Any]:
    """Compare an independent replay against the immutable submitted result."""
    operation = task.get("operation")
    if operation not in REPLAYABLE_OPERATIONS:
        raise VerificationError(
            "VERIFICATION_POLICY_MISSING",
            f"No replay policy is registered for operation {operation!r}",
        )
    expected_input_hash = task_input_fingerprint(task)
    if not isinstance(replay_input_hash, str) or not _HASH_RE.fullmatch(replay_input_hash):
        raise VerificationError("REPLAY_INPUT_HASH_REQUIRED", "replay_input_hash must be a lowercase SHA-256 digest")
    if replay_input_hash != expected_input_hash:
        raise VerificationError("REPLAY_INPUT_MISMATCH", "Verifier replay was not bound to the exact task inputs")

    try:
        original_value = json.loads(original_output_json)
    except (TypeError, json.JSONDecodeError) as exc:
        raise VerificationError("PERSISTED_OUTPUT_INVALID", "Persisted primary output is not valid JSON") from exc
    original_canonical = canonical_json(original_value)
    original_digest = hashlib.sha256(original_canonical.encode("utf-8")).hexdigest()
    if not isinstance(original_output_hash, str) or not _HASH_RE.fullmatch(original_output_hash):
        raise VerificationError("PERSISTED_OUTPUT_HASH_INVALID", "Persisted primary output hash is invalid")
    if original_digest != original_output_hash:
        raise VerificationError("PERSISTED_OUTPUT_HASH_MISMATCH", "Persisted primary output failed its integrity check")

    if not isinstance(replay_output, dict):
        raise VerificationError("INVALID_REPLAY_OUTPUT", "replay_output must be a JSON object")
    replay_canonical = canonical_json(replay_output)
    if len(replay_canonical.encode("utf-8")) > MAX_OUTPUT_BYTES:
        raise VerificationError("REPLAY_OUTPUT_TOO_LARGE", f"Replay output exceeds {MAX_OUTPUT_BYTES} bytes")
    replay_digest = hashlib.sha256(replay_canonical.encode("utf-8")).hexdigest()
    matched = replay_digest == original_digest
    evidence = {
        "method": "independent_replay_sha256",
        "domain": task["domain"],
        "operation": operation,
        "input_fingerprint_sha256": expected_input_hash,
        "original_output_sha256": original_digest,
        "replay_output_sha256": replay_digest,
        "match": matched,
        "scope": "exact_replay_reproducibility",
    }
    return {
        "decision": "pass" if matched else "fail",
        "match": matched,
        "original_output_sha256": original_digest,
        "replay_output_sha256": replay_digest,
        "input_fingerprint_sha256": expected_input_hash,
        "evidence": evidence,
    }
