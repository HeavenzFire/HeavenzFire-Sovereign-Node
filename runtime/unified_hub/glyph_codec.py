"""Reversible hieroglyph presentation codec for immutable CDEF JSON records.

The glyph stream is a transport/display representation. The original UTF-8 JSON
bytes are preserved exactly inside the encoded stream; no task execution or
audit-chain mutation occurs here.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

FORMAT = "HF-CDEF-GLYPH/1"
MAX_RECORD_BYTES = 160_000
NIBBLES = tuple("𓀀𓀁𓀂𓀃𓀄𓀅𓀆𓀇𓀈𓀉𓀊𓀋𓀌𓀍𓀎𓀏")
NIBBLE_TO_VALUE = {glyph: index for index, glyph in enumerate(NIBBLES)}
STATE_GLYPHS = {
    "pending": "𓏤", "ready": "𓊹", "awaiting_guardian": "𓋹",
    "approved": "𓂻", "leased": "𓉐", "awaiting_verification": "𓇳",
    "completed": "𓆣", "failed": "𓃹", "cancelled": "𓈖",
    "blocked": "𓂀", "upstream_blocked": "𓊖", "unschedulable": "𓏛",
    "unknown": "𓐍",
}
EVENT_GLYPHS = {
    "task_authorized": "𓍿", "guardian_approved": "𓍿", "task_claimed": "𓂡",
    "task_completed": "𓆑", "lease_issued": "𓂡", "output_submitted": "𓇯", "independent_verification": "𓇼",
    "task_cancelled": "𓈗", "dependency_blocked": "𓊃",
    "lease_expired": "𓏲", "unknown": "𓐍",
}
_HEADER = re.compile(r"^HF-CDEF-GLYPH/1:([^:]):([^:]):([𓀀-𓀏]*):([0-9a-f]{64})$")

class GlyphCodecError(ValueError):
    """Invalid, corrupt, or unsupported glyph record."""

def _glyphs_for_bytes(raw: bytes) -> str:
    return "".join(NIBBLES[b >> 4] + NIBBLES[b & 15] for b in raw)

def _bytes_from_glyphs(value: str) -> bytes:
    if len(value) % 2:
        raise GlyphCodecError("glyph payload has an incomplete byte")
    try:
        return bytes((NIBBLE_TO_VALUE[value[i]] << 4) | NIBBLE_TO_VALUE[value[i + 1]]
                     for i in range(0, len(value), 2))
    except KeyError as exc:
        raise GlyphCodecError("glyph payload contains an unknown symbol") from exc

def encode_json(original_json: str, state: str = "unknown", event: str = "unknown") -> str:
    """Encode exact JSON text; caller-owned source string is not normalized."""
    if not isinstance(original_json, str):
        raise GlyphCodecError("original_json must be a string")
    raw = original_json.encode("utf-8")
    if len(raw) > MAX_RECORD_BYTES:
        raise GlyphCodecError(f"record exceeds {MAX_RECORD_BYTES} UTF-8 bytes")
    try:
        parsed = json.loads(original_json, parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
    except (ValueError, json.JSONDecodeError) as exc:
        raise GlyphCodecError("original_json must contain valid JSON") from exc
    if not isinstance(parsed, (dict, list)):
        raise GlyphCodecError("record JSON must be an object or array")
    state_glyph = STATE_GLYPHS.get(state.lower(), STATE_GLYPHS["unknown"])
    event_glyph = EVENT_GLYPHS.get(event.lower(), EVENT_GLYPHS["unknown"])
    digest = hashlib.sha256(raw).hexdigest()
    return f"{FORMAT}:{state_glyph}:{event_glyph}:{_glyphs_for_bytes(raw)}:{digest}"

def decode_glyphs(glyph_record: str) -> dict[str, Any]:
    """Restore the exact source JSON string and verify its byte-level digest."""
    if not isinstance(glyph_record, str):
        raise GlyphCodecError("glyph_record must be a string")
    parts = glyph_record.split(":")
    if len(parts) != 5 or parts[0] != FORMAT:
        raise GlyphCodecError("unsupported glyph record format")
    _, state_glyph, event_glyph, payload, expected_digest = parts
    if state_glyph not in STATE_GLYPHS.values() or event_glyph not in EVENT_GLYPHS.values():
        raise GlyphCodecError("unknown state or event glyph")
    raw = _bytes_from_glyphs(payload)
    if len(raw) > MAX_RECORD_BYTES:
        raise GlyphCodecError(f"restored record exceeds {MAX_RECORD_BYTES} UTF-8 bytes")
    actual_digest = hashlib.sha256(raw).hexdigest()
    if actual_digest != expected_digest:
        raise GlyphCodecError("glyph payload checksum mismatch")
    try:
        original_json = raw.decode("utf-8")
        restored = json.loads(original_json)
    except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
        raise GlyphCodecError("restored payload is not valid UTF-8 JSON") from exc
    if not isinstance(restored, (dict, list)):
        raise GlyphCodecError("restored JSON must be an object or array")
    return {
        "format": FORMAT,
        "state_glyph": state_glyph,
        "event_glyph": event_glyph,
        "original_json": original_json,
        "restored": restored,
        "sha256": actual_digest,
        "integrity": "verified",
    }

def glyph_record(record: dict[str, Any], state: str | None = None,
                 event: str | None = None) -> dict[str, Any]:
    """Create inspectable glyph metadata while leaving record untouched."""
    original_json = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
    state = str(state if state is not None else record.get("status", record.get("state", "unknown")))
    event = str(event if event is not None else record.get("event", "unknown"))
    encoded = encode_json(original_json, state, event)
    return {
        "state": state,
        "state_glyph": STATE_GLYPHS.get(state.lower(), STATE_GLYPHS["unknown"]),
        "event": event,
        "event_glyph": EVENT_GLYPHS.get(event.lower(), EVENT_GLYPHS["unknown"]),
        "glyph_record": encoded,
        "sha256": hashlib.sha256(original_json.encode("utf-8")).hexdigest(),
    }
