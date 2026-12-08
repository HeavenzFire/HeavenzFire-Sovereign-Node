"""Unit tests for the HFG-1 reversible hieroglyph codec."""
import unittest

from glyph_storage import ALPHABET, GlyphRecordError, decode_record, encode_record


class GlyphStorageTests(unittest.TestCase):
    def test_round_trip_empty_and_binary_payloads(self):
        for payload in (b"", bytes(range(256)), "HeavenzFire • CDEF • 𓀀".encode("utf-8")):
            with self.subTest(length=len(payload)):
                glyphs = encode_record(payload)
                self.assertTrue(glyphs)
                self.assertEqual(decode_record(glyphs), payload)

    def test_whitespace_between_glyphs_is_ignored(self):
        payload = b"HFG whitespace"
        glyphs = encode_record(payload)
        spaced = " ".join(glyphs)
        self.assertEqual(decode_record(spaced), payload)

    def test_corrupted_payload_is_rejected_by_sha256(self):
        glyphs = encode_record(b"integrity")
        replacement = ALPHABET[1] if glyphs[-1] != ALPHABET[1] else ALPHABET[2]
        corrupted = glyphs[:-1] + replacement
        with self.assertRaisesRegex(GlyphRecordError, "SHA-256"):
            decode_record(corrupted)

    def test_unknown_symbol_and_incomplete_byte_are_rejected(self):
        with self.assertRaisesRegex(GlyphRecordError, "unknown symbol"):
            decode_record("A" + ALPHABET[0])
        with self.assertRaisesRegex(GlyphRecordError, "incomplete byte"):
            decode_record(ALPHABET[0])

    def test_encoder_rejects_non_bytes(self):
        with self.assertRaises(TypeError):
            encode_record("not bytes")


if __name__ == "__main__":
    unittest.main()
