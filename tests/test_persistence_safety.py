import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import main


class PersistenceFailClosedTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp.name)
        self.data_file = self.data_dir / "technamooz_state.json"
        self.links_before = dict(main.LINKS)
        self.subs_before = dict(main.SUBS)
        self.auth_before = dict(main.AUTH)
        self.telegram_before = dict(main.BOT_SETTINGS)

    def tearDown(self):
        main.LINKS.clear()
        main.LINKS.update(self.links_before)
        main.SUBS.clear()
        main.SUBS.update(self.subs_before)
        main.AUTH.clear()
        main.AUTH.update(self.auth_before)
        main.BOT_SETTINGS.clear()
        main.BOT_SETTINGS.update(self.telegram_before)
        self.temp.cleanup()

    async def test_corrupt_existing_state_fails_closed_and_preserves_file(self):
        original = '{"links": {"customer": '
        self.data_file.write_text(original, encoding="utf-8")
        with patch.object(main, "DATA_DIR", self.data_dir), patch.object(main, "DATA_FILE", self.data_file):
            with self.assertRaisesRegex(RuntimeError, "refusing to start"):
                await main.load_state()
        self.assertEqual(self.data_file.read_text(encoding="utf-8"), original)

    async def test_invalid_state_shape_fails_closed(self):
        original = json.dumps({"links": [], "subs": {}})
        self.data_file.write_text(original, encoding="utf-8")
        with patch.object(main, "DATA_DIR", self.data_dir), patch.object(main, "DATA_FILE", self.data_file):
            with self.assertRaisesRegex(RuntimeError, "invalid"):
                await main.load_state()
        self.assertEqual(self.data_file.read_text(encoding="utf-8"), original)

    async def test_valid_state_loads_and_normalizes_legacy_xhttp_protocol(self):
        payload = {
            "links": {"legacy-id": {"protocol": "xhttp-stream-one"}},
            "subs": {"group-id": {"name": "POMP NET"}},
            "telegram": {"enabled": False},
            "username": "ci-admin",
            "password_hash": "test-hash",
        }
        self.data_file.write_text(json.dumps(payload), encoding="utf-8")
        with patch.object(main, "DATA_DIR", self.data_dir), patch.object(main, "DATA_FILE", self.data_file):
            await main.load_state()
        self.assertEqual(main.LINKS["legacy-id"]["protocol"], "xhttp-stream-up")
        self.assertIn("group-id", main.SUBS)
        self.assertEqual(main.AUTH["username"], "ci-admin")

    async def test_save_state_writes_parseable_private_file(self):
        main.LINKS.clear()
        main.LINKS["test-id"] = {"label": "POMP NET"}
        with patch.object(main, "DATA_DIR", self.data_dir), patch.object(main, "DATA_FILE", self.data_file):
            await main.save_state()
        saved = json.loads(self.data_file.read_text(encoding="utf-8"))
        self.assertIn("test-id", saved["links"])
        self.assertEqual(self.data_file.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
