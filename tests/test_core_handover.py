import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

import main


class FakeCore:
    clients = []

    @classmethod
    def from_env(cls):
        return cls()

    async def list_inbounds(self):
        return [{
            "id": 7,
            "enable": True,
            "protocol": "vless",
            "port": 443,
            "settings": json.dumps({"clients": list(self.clients)}),
            "streamSettings": json.dumps({"network": "ws"}),
        }]

    async def add_client(self, inbound_id, **kwargs):
        self.clients.append({
            "id": kwargs["client_uuid"],
            "email": kwargs["email"],
            "enable": kwargs.get("enable", True),
            "totalGB": kwargs.get("total_bytes", 0),
            "expiryTime": kwargs.get("expiry_time_ms", 0),
            "limitIp": kwargs.get("limit_ip", 0),
            "flow": kwargs.get("flow", ""),
            "subId": kwargs.get("sub_id", ""),
        })

    async def client_traffic(self, email):
        return {"up": 1024, "down": 2048}

    async def online_clients(self):
        return []

    async def close(self):
        return None


class CoreHandoverTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old_links = dict(main.LINKS)
        self.old_subs = dict(main.SUBS)
        self.old_clients = list(FakeCore.clients)
        main.LINKS.clear()
        main.SUBS.clear()
        FakeCore.clients = []
        main.app.dependency_overrides[main.require_auth] = lambda: "ci-session"

    async def asyncTearDown(self):
        main.LINKS.clear()
        main.LINKS.update(self.old_links)
        main.SUBS.clear()
        main.SUBS.update(self.old_subs)
        FakeCore.clients = self.old_clients
        main.app.dependency_overrides.clear()

    def core_env(self):
        return patch.dict(os.environ, {
            "XUI_BASE_URL": "https://core.example/",
            "XUI_USERNAME": "ci-admin",
            "XUI_PASSWORD": "ci-secret",
            "XUI_INBOUND_ID": "7",
            "XUI_SUB_URL_TEMPLATE": "https://sub.example/sub/{sub_id}",
        }, clear=False)

    async def test_real_core_create_and_list_flow_uses_native_client_records(self):
        with tempfile.TemporaryDirectory() as tmp, self.core_env(), \
             patch.object(main.XUIClient, "from_env", side_effect=FakeCore.from_env), \
             patch.object(main, "DATA_DIR", Path(tmp)), \
             patch.object(main, "DATA_FILE", Path(tmp) / "panel-state.json"):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=main.app),
                base_url="https://pompnet.example",
            ) as client:
                created = await client.post("/api/links", json={
                    "label": "POMP NET VIP TEST",
                    "protocol": "vless-ws",
                    "limit_value": 2,
                    "limit_unit": "GB",
                    "expires_days": 30,
                    "ip_limit": 2,
                })
                self.assertEqual(created.status_code, 200, created.text)
                payload = created.json()
                self.assertEqual(payload["link"]["core"], "3x-ui")
                self.assertEqual(payload["link"]["label"], "POMP NET VIP TEST")
                self.assertEqual(payload["link"]["limit_bytes"], 2 * 1024**3)
                self.assertTrue(payload["subscription_url"].startswith("https://sub.example/sub/"))
                self.assertEqual(len(FakeCore.clients), 1)

                listed = await client.get("/api/links")
                self.assertEqual(listed.status_code, 200, listed.text)
                self.assertEqual(listed.json()["source"], "core")
                self.assertEqual(len(listed.json()["links"]), 1)
                self.assertEqual(listed.json()["links"][0]["used_bytes"], 3072)

                self.assertTrue((Path(tmp) / "panel-state.json").exists())

    async def test_readiness_checks_live_core_and_configured_inbound(self):
        with self.core_env(), patch.object(
            main.XUIClient, "from_env", side_effect=FakeCore.from_env
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=main.app),
                base_url="https://pompnet.example",
            ) as client:
                response = await client.get("/ready")
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["status"], "ready")
                self.assertEqual(response.json()["core"], "connected")

    async def test_readiness_fails_closed_when_core_is_not_configured(self):
        with patch.dict(os.environ, {}, clear=True):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=main.app),
                base_url="http://testserver",
            ) as client:
                response = await client.get("/ready")
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()["reason"], "core_not_configured")

    async def test_qr_endpoint_returns_a_real_png(self):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app),
            base_url="http://testserver",
        ) as client:
            response = await client.get("/api/qr", params={"data": "vless://test"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["content-type"], "image/png")
            self.assertTrue(response.content.startswith(bytes.fromhex("89504e470d0a1a0a")))

    async def test_restore_rejects_non_object_json_with_400(self):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app),
            base_url="http://testserver",
        ) as client:
            response = await client.post("/api/restore", json=["not", "an", "object"])
            self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
