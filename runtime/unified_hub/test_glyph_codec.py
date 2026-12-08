"""Python tests for reversible CDEF hieroglyph records."""
import copy
import hashlib
import json
import unittest
from glyph_codec import GlyphCodecError, decode_glyphs, encode_json, glyph_record

class GlyphCodecTests(unittest.TestCase):
    def test_round_trip_preserves_exact_json_text(self):
        original = '{ "task_id" : "alpha", "status":"completed", "n": 1, "unicode":"𓂀" }\n'
        decoded = decode_glyphs(encode_json(original, "completed", "task_completed"))
        self.assertEqual(decoded["original_json"], original)
        self.assertEqual(decoded["restored"], json.loads(original))
        self.assertEqual(decoded["integrity"], "verified")

    def test_object_key_order_and_whitespace_are_not_rewritten(self):
        original = '{"z":1, "a":2}'
        self.assertEqual(decode_glyphs(encode_json(original))["original_json"], original)

    def test_tampering_is_detected(self):
        encoded = encode_json('{"task_id":"x"}')
        pieces = encoded.split(":")
        pieces[3] = pieces[3][:-2] + "𓀀𓀀"
        with self.assertRaisesRegex(GlyphCodecError, "checksum"):
            decode_glyphs(":".join(pieces))

    def test_invalid_json_rejected(self):
        with self.assertRaises(GlyphCodecError):
            encode_json('{"not-json":')

    def test_unknown_symbols_rejected(self):
        with self.assertRaises(GlyphCodecError):
            decode_glyphs("HF-CDEF-GLYPH/1:𓏤:𓐍:🜁: " + "0"*64)

    def test_state_symbols_are_distinct(self):
        from glyph_codec import STATE_GLYPHS
        self.assertEqual(len(set(STATE_GLYPHS.values())), len(STATE_GLYPHS))

    def test_glyph_view_does_not_mutate_source_record(self):
        source = {"task_id":"a","status":"completed","event":"task_completed","details":{"v":1}}
        before = copy.deepcopy(source)
        view = glyph_record(source)
        self.assertEqual(source, before)
        self.assertEqual(decode_glyphs(view["glyph_record"])["restored"], source)

    def test_size_limit(self):
        with self.assertRaisesRegex(GlyphCodecError, "exceeds"):
            encode_json('{"x":"' + ("a" * 1_048_576) + '"}')

if __name__ == "__main__":
    unittest.main()
