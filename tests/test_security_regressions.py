import json
import unittest
from unittest.mock import patch

from starlette.requests import Request

import main


class SecurityRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_captcha_answer_is_never_returned_by_api(self):
        payload = await main.get_captcha()
        self.assertIn("captcha_id", payload)
        self.assertIn("image_url", payload)
        self.assertNotIn("captcha_code", payload)
        self.assertNotIn("code", payload)

        response = await main.captcha_image(payload["captcha_id"])
        self.assertEqual(response.media_type, "image/png")
        self.assertTrue(response.body.startswith(bytes.fromhex("89504e470d0a1a0a")))
        self.assertIn("no-store", response.headers.get("cache-control", ""))

    async def test_expired_or_unknown_captcha_image_is_not_served(self):
        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as caught:
            await main.captcha_image("not-a-real-captcha")
        self.assertEqual(caught.exception.status_code, 404)

    async def test_unauthenticated_me_does_not_disclose_admin_username(self):
        request = Request({
            "type": "http", "method": "GET", "path": "/api/me",
            "headers": [], "query_string": b"", "scheme": "http",
            "server": ("test", 80), "client": ("127.0.0.1", 1234),
        })
        payload = await main.api_me(request)
        self.assertFalse(payload["authenticated"])
        self.assertNotIn("username", payload)

    async def test_backup_never_exports_telegram_bot_token(self):
        previous = main.BOT_SETTINGS.get("token", "")
        main.BOT_SETTINGS["token"] = "test-secret-token-must-not-leak"
        try:
            response = await main.download_backup(None)
            payload = json.loads(response.body.decode("utf-8"))
            self.assertEqual(payload["telegram"].get("token"), "")
            self.assertNotIn("test-secret-token-must-not-leak", response.body.decode("utf-8"))
        finally:
            main.BOT_SETTINGS["token"] = previous

    async def test_core_mode_does_not_seed_a_fake_local_customer(self):
        previous_links = dict(main.LINKS)
        try:
            main.LINKS.clear()
            with patch.dict("os.environ", {
                "XUI_BASE_URL": "https://panel.example/",
                "XUI_USERNAME": "admin",
                "XUI_PASSWORD": "secret",
                "XUI_INBOUND_ID": "7",
            }, clear=False):
                await main.ensure_default_link()
                self.assertEqual(main.LINKS, {})
        finally:
            main.LINKS.clear()
            main.LINKS.update(previous_links)

    async def test_untrusted_forwarded_ip_headers_are_ignored(self):
        request = Request({
            "type": "http", "method": "GET", "path": "/",
            "headers": [(b"cf-connecting-ip", b"203.0.113.99"),
                        (b"x-forwarded-for", b"203.0.113.99")],
            "query_string": b"", "scheme": "http",
            "server": ("test", 80), "client": ("10.0.0.8", 1234),
        })
        with patch.object(main, "TRUST_PROXY_HEADERS", False):
            self.assertEqual(main.client_ip(request), "10.0.0.8")


if __name__ == "__main__":
    unittest.main()
