import json
import os
import unittest
from unittest.mock import patch

import httpx

from xui_adapter import XUIClient, XUIError, adapter_configured


class XUIAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_login_and_list_inbounds_use_authenticated_api(self):
        seen = []

        async def handler(request):
            seen.append((request.method, request.url.path))
            if request.url.path == "/login":
                self.assertEqual(
                    request.content.decode(),
                    "username=admin&password=secret",
                )
                return httpx.Response(200, json={"success": True, "msg": "ok"})
            return httpx.Response(200, json={"success": True, "obj": [{"id": 7}]})

        client = XUIClient(
            "https://panel.example/", "admin", "secret",
            transport=httpx.MockTransport(handler),
        )
        try:
            self.assertEqual(await client.list_inbounds(), [{"id": 7}])
            self.assertEqual(seen, [
                ("POST", "/login"),
                ("GET", "/panel/api/inbounds/list"),
            ])
        finally:
            await client.close()

    async def test_add_client_sends_native_3x_ui_payload(self):
        async def handler(request):
            if request.url.path == "/login":
                return httpx.Response(200, json={"success": True})
            body = json.loads(request.content)
            self.assertEqual(request.url.path, "/panel/api/inbounds/addClient")
            self.assertEqual(body["id"], 7)
            settings = json.loads(body["settings"])
            self.assertEqual(settings["clients"][0], {
                "id": "00000000-0000-4000-8000-000000000001",
                "email": "customer-1",
                "enable": True,
                "limitIp": 2,
                "totalGB": 3 * 1024**3,
                "expiryTime": 1700000000000,
                "flow": "xtls-rprx-vision",
                "subId": "sub-token",
            })
            return httpx.Response(200, json={"success": True, "msg": "added"})

        client = XUIClient(
            "https://panel.example", "admin", "secret",
            transport=httpx.MockTransport(handler),
        )
        try:
            await client.add_client(
                7,
                client_uuid="00000000-0000-4000-8000-000000000001",
                email="customer-1",
                total_gb=3,
                expiry_time_ms=1700000000000,
                limit_ip=2,
                flow="xtls-rprx-vision",
                sub_id="sub-token",
            )
        finally:
            await client.close()

    async def test_api_rejection_is_not_reported_as_success(self):
        async def handler(request):
            if request.url.path == "/login":
                return httpx.Response(200, json={"success": True})
            return httpx.Response(200, json={"success": False, "msg": "invalid inbound"})

        client = XUIClient(
            "https://panel.example", "admin", "secret",
            transport=httpx.MockTransport(handler),
        )
        try:
            with self.assertRaisesRegex(XUIError, "invalid inbound"):
                await client.list_inbounds()
        finally:
            await client.close()

    async def test_update_client_uses_native_update_endpoint(self):
        seen = []

        async def handler(request):
            seen.append((request.method, request.url.path))
            if request.url.path == "/login":
                return httpx.Response(200, json={"success": True})
            body = json.loads(request.content)
            self.assertEqual(body["id"], 7)
            client = json.loads(body["settings"])["clients"][0]
            self.assertEqual(client["id"], "00000000-0000-4000-8000-000000000001")
            self.assertEqual(client["enable"], False)
            return httpx.Response(200, json={"success": True})

        client = XUIClient(
            "https://panel.example", "admin", "secret",
            transport=httpx.MockTransport(handler),
        )
        try:
            await client.update_client(7, {
                "id": "00000000-0000-4000-8000-000000000001",
                "email": "customer-1",
                "enable": False,
                "limitIp": 2,
                "totalGB": 3 * 1024**3,
                "expiryTime": 1700000000000,
                "flow": "",
                "subId": "sub-token",
            })
            self.assertEqual(seen[-1], (
                "POST",
                "/panel/api/inbounds/updateClient/00000000-0000-4000-8000-000000000001",
            ))
        finally:
            await client.close()

    async def test_reset_traffic_uses_native_endpoint(self):
        seen = []

        async def handler(request):
            seen.append((request.method, request.url.path))
            if request.url.path == "/login":
                return httpx.Response(200, json={"success": True})
            return httpx.Response(200, json={"success": True})

        client = XUIClient(
            "https://panel.example", "admin", "secret",
            transport=httpx.MockTransport(handler),
        )
        try:
            await client.reset_client_traffic(7, "customer-1")
            self.assertEqual(seen[-1], (
                "POST",
                "/panel/api/inbounds/7/resetClientTraffic/customer-1",
            ))
        finally:
            await client.close()

    def test_adapter_requires_all_connection_settings(self):
        keys = ("XUI_BASE_URL", "XUI_USERNAME", "XUI_PASSWORD", "XUI_INBOUND_ID")
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(adapter_configured())
        with patch.dict(os.environ, {
            "XUI_BASE_URL": "https://panel.example",
            "XUI_USERNAME": "admin",
            "XUI_PASSWORD": "secret",
            "XUI_INBOUND_ID": "7",
        }, clear=True):
            self.assertTrue(adapter_configured())


    async def test_add_client_preserves_exact_byte_quota(self):
        async def handler(request):
            if request.url.path == "/login":
                return httpx.Response(200, json={"success": True})
            body = json.loads(request.content)
            client = json.loads(body["settings"])["clients"][0]
            self.assertEqual(client["totalGB"], 512 * 1024**2)
            return httpx.Response(200, json={"success": True})
        client = XUIClient("https://panel.example", "admin", "secret", transport=httpx.MockTransport(handler))
        try:
            await client.add_client(7, client_uuid="00000000-0000-4000-8000-000000000001",
                email="customer-1", total_bytes=512 * 1024**2)
        finally:
            await client.close()

    async def test_online_and_last_online_use_native_endpoints(self):
        seen = []
        async def handler(request):
            seen.append((request.method, request.url.path))
            if request.url.path == "/login":
                return httpx.Response(200, json={"success": True})
            if request.url.path.endswith("/onlines"):
                return httpx.Response(200, json={"success": True, "obj": ["user-1"]})
            return httpx.Response(200, json={"success": True, "obj": {"user-1": 1700000000000}})
        client = XUIClient("https://panel.example", "admin", "secret", transport=httpx.MockTransport(handler))
        try:
            self.assertEqual(await client.online_clients(), ["user-1"])
            self.assertEqual(await client.last_online(), {"user-1": 1700000000000})
            self.assertIn(("POST", "/panel/api/inbounds/onlines"), seen)
            self.assertIn(("POST", "/panel/api/inbounds/lastOnline"), seen)
        finally:
            await client.close()

    async def test_private_subscription_fetch_template_is_used(self):
        from xui_adapter import subscription_fetch_url
        with patch.dict(os.environ, {
            "XUI_SUB_FETCH_TEMPLATE": "http://127.0.0.1:2096/sub/{sub_id}",
            "XUI_SUB_URL_TEMPLATE": "https://control.example/sub/{sub_id}",
        }, clear=True):
            self.assertEqual(subscription_fetch_url("abc-123"), "http://127.0.0.1:2096/sub/abc-123")


if __name__ == "__main__":
    unittest.main()
