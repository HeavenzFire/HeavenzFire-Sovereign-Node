"""HFG-1 reversible glyph records for CDEF audit-event dual storage.

Each byte is represented by two Egyptian Hieroglyph Unicode code points.
The record header carries a format marker, payload length, and SHA-256 digest.
This is an encoding format, not encryption or compression.
"""
from __future__ import annotations

import hashlib
import struct

ALPHABET = tuple(chr(0x13000 + value) for value in range(16))
_REVERSE = {glyph: value for value, glyph in enumerate(ALPHABET)}
_MAGIC = b"HFG1"
_HEADER_SIZE = 40
_MAX_PAYLOAD_BYTES = 1_048_576


class GlyphRecordError(ValueError):
    """Raised when an HFG-1 glyph record is malformed or corrupt."""


def encode_record(payload: bytes) -> str:
    """Encode bytes into a self-describing HFG-1 hieroglyph sequence."""
    if not isinstance(payload, bytes):
        raise TypeError("payload must be bytes")
    if len(payload) > _MAX_PAYLOAD_BYTES:
        raise GlyphRecordError("payload exceeds HFG-1 size limit")
    header = _MAGIC + struct.pack(">I", len(payload)) + hashlib.sha256(payload).digest()
    record = header + payload
    return "".join(
        ALPHABET[byte >> 4] + ALPHABET[byte & 0x0F]
        for byte in record
    )


def decode_record(glyphs: str) -> bytes:
    """Decode HFG-1 glyphs and verify framing, length, and SHA-256."""
    if not isinstance(glyphs, str):
        raise TypeError("glyphs must be a string")
    compact = "".join(char for char in glyphs if not char.isspace())
    if len(compact) > (_HEADER_SIZE + _MAX_PAYLOAD_BYTES) * 2:
        raise GlyphRecordError("glyph sequence exceeds HFG-1 size limit")
    if len(compact) % 2:
        raise GlyphRecordError("glyph sequence contains an incomplete byte")
    record = bytearray()
    for offset in range(0, len(compact), 2):
        try:
            high = _REVERSE[compact[offset]]
            low = _REVERSE[compact[offset + 1]]
        except KeyError as exc:
            raise GlyphRecordError("glyph sequence contains an unknown symbol") from exc
        record.append((high << 4) | low)
    if len(record) < _HEADER_SIZE or bytes(record[:4]) != _MAGIC:
        raise GlyphRecordError("invalid HFG-1 header")
    length = struct.unpack(">I", record[4:8])[0]
    if length > _MAX_PAYLOAD_BYTES or len(record) != _HEADER_SIZE + length:
        raise GlyphRecordError("HFG-1 payload length mismatch")
    expected = bytes(record[8:40])
    payload = bytes(record[40:])
    if not hashlib.sha256(payload).digest() == expected:
        raise GlyphRecordError("HFG-1 payload SHA-256 mismatch")
    return payload
