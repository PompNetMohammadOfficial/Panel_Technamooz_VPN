import json
import unittest

from main import decode_persisted_state
from pathlib import Path


class PersistedStateValidationTests(unittest.TestCase):
    def test_accepts_valid_existing_state_shape(self):
        state = {
            "links": {"link-1": {"protocol": "vless-ws"}},
            "subs": {"group-1": {"link_ids": ["link-1"]}},
            "telegram": {"admin_ids": "123"},
            "username": "admin",
            "password_hash": "stored-hash",
        }
        decoded = decode_persisted_state(json.dumps(state))
        self.assertEqual(decoded["links"]["link-1"]["protocol"], "vless-ws")
        self.assertEqual(decoded["subs"]["group-1"]["link_ids"], ["link-1"])

    def test_rejects_invalid_json(self):
        with self.assertRaises(json.JSONDecodeError):
            decode_persisted_state("{broken")

    def test_rejects_non_object_root(self):
        with self.assertRaisesRegex(ValueError, "root"):
            decode_persisted_state("[]")

    def test_rejects_invalid_collection_types(self):
        with self.assertRaisesRegex(ValueError, "state.links"):
            decode_persisted_state(json.dumps({"links": [], "subs": {}}))

        with self.assertRaisesRegex(ValueError, "state.subs"):
            decode_persisted_state(json.dumps({"links": {}, "subs": None}))

    def test_rejects_malformed_records_before_state_is_loaded(self):
        with self.assertRaisesRegex(ValueError, "every state.links entry"):
            decode_persisted_state(json.dumps({"links": {"bad": "not-an-object"}}))


class ProductBrandPaletteTests(unittest.TestCase):
    def test_primary_brand_palette_uses_blue_and_violet_accents(self):
        pages = (Path(__file__).resolve().parents[1] / "pages.py").read_text(encoding="utf-8")
        self.assertIn("--accent: #37BBFE", pages)
        self.assertIn("--accent-hover: #6f2cff", pages)
        self.assertIn("POMP NET MOHAMMAD", pages)
        self.assertNotIn("rgba(239, 35, 60", pages)
        self.assertNotIn("rgba(114, 9, 183", pages)


if __name__ == "__main__":
    unittest.main()
