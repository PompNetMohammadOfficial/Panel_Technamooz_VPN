"""Authenticated adapter for the existing 3x-ui v2.9.4 API.

This module deliberately talks to 3x-ui over its HTTP API. It never opens or
writes the panel's SQLite database. Configure XUI_BASE_URL, XUI_USERNAME,
XUI_PASSWORD and (for client mutations) XUI_INBOUND_ID.
"""
from __future__ import annotations

import json
import os
from typing import Any
from urllib.parse import quote

import httpx


class XUIError(RuntimeError):
    """Raised when the configured 3x-ui API cannot complete an operation."""


class XUIClient:
    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        *,
        timeout: float = 12.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        base_url = base_url.strip().rstrip("/") + "/"
        if not base_url.startswith(("https://", "http://")):
            raise ValueError("XUI_BASE_URL must be an absolute http(s) URL")
        if not username or not password:
            raise ValueError("3x-ui credentials are required")
        self.base_url = base_url
        self.username = username
        self.password = password
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=timeout,
            follow_redirects=True,
            transport=transport,
        )
        self._authenticated = False

    @classmethod
    def from_env(cls) -> "XUIClient":
        return cls(
            os.environ.get("XUI_BASE_URL", ""),
            os.environ.get("XUI_USERNAME", ""),
            os.environ.get("XUI_PASSWORD", ""),
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def _json_request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = await self._http.request(method, path.lstrip("/"), **kwargs)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            self._authenticated = False
            raise XUIError(f"3x-ui API request failed: {method} {path}") from exc
        if not isinstance(payload, dict):
            raise XUIError("3x-ui API returned an unexpected response")
        if payload.get("success") is False:
            raise XUIError(str(payload.get("msg") or "3x-ui rejected the operation"))
        return payload

    async def login(self) -> None:
        payload = await self._json_request(
            "POST",
            "login",
            data={"username": self.username, "password": self.password},
        )
        if payload.get("success") is not True:
            raise XUIError(str(payload.get("msg") or "3x-ui authentication failed"))
        self._authenticated = True

    async def _ensure_login(self) -> None:
        if not self._authenticated:
            await self.login()

    async def list_inbounds(self) -> list[dict[str, Any]]:
        await self._ensure_login()
        payload = await self._json_request("GET", "panel/api/inbounds/list")
        items = payload.get("obj")
        if not isinstance(items, list):
            raise XUIError("3x-ui returned no valid inbound list")
        return [item for item in items if isinstance(item, dict)]

    async def add_client(
        self,
        inbound_id: int,
        *,
        client_uuid: str,
        email: str,
        total_gb: int = 0,
        total_bytes: int | None = None,
        expiry_time_ms: int = 0,
        limit_ip: int = 0,
        flow: str = "",
        enable: bool = True,
        sub_id: str = "",
    ) -> None:
        if inbound_id <= 0 or not client_uuid or not email:
            raise ValueError("inbound_id, client_uuid and email are required")
        await self._ensure_login()
        client = {
            "id": client_uuid,
            "email": email,
            "enable": bool(enable),
            "limitIp": max(0, int(limit_ip)),
            "totalGB": max(0, int(total_bytes)) if total_bytes is not None else max(0, int(total_gb)) * 1024**3,
            "expiryTime": max(0, int(expiry_time_ms)),
            "flow": flow,
            "subId": sub_id,
        }
        settings = json.dumps({"clients": [client]}, separators=(",", ":"))
        await self._json_request(
            "POST",
            "panel/api/inbounds/addClient",
            json={"id": inbound_id, "settings": settings},
        )

    async def delete_client(self, inbound_id: int, client_uuid: str) -> None:
        if inbound_id <= 0 or not client_uuid:
            raise ValueError("inbound_id and client_uuid are required")
        await self._ensure_login()
        await self._json_request(
            "POST",
            f"panel/api/inbounds/{inbound_id}/delClient/{client_uuid}",
        )

    async def client_traffic(self, email: str) -> dict[str, Any]:
        if not email:
            raise ValueError("email is required")
        await self._ensure_login()
        payload = await self._json_request(
            "GET", f"panel/api/inbounds/getClientTraffics/{quote(email, safe='')}"
        )
        item = payload.get("obj")
        if not isinstance(item, dict):
            raise XUIError("3x-ui returned no traffic record for this client")
        return item

    async def online_clients(self) -> list[str]:
        """Return real online client emails reported by the core."""
        await self._ensure_login()
        payload = await self._json_request("POST", "panel/api/inbounds/onlines")
        items = payload.get("obj")
        if not isinstance(items, list):
            raise XUIError("3x-ui returned an invalid online-client list")
        return [str(x) for x in items if isinstance(x, str) and x]

    async def last_online(self) -> dict[str, int]:
        """Return core-reported last-online timestamps keyed by client email."""
        await self._ensure_login()
        payload = await self._json_request("POST", "panel/api/inbounds/lastOnline")
        items = payload.get("obj")
        if not isinstance(items, dict):
            raise XUIError("3x-ui returned an invalid last-online map")
        result = {}
        for email, stamp in items.items():
            try:
                result[str(email)] = int(stamp)
            except (TypeError, ValueError):
                continue
        return result

    async def client_ips(self, email: str) -> list[str]:
        """Return the IP history reported by the core, when available."""
        if not email:
            raise ValueError("email is required")
        await self._ensure_login()
        payload = await self._json_request(
            "POST", f"panel/api/inbounds/clientIps/{quote(email, safe='')}"
        )
        items = payload.get("obj")
        if isinstance(items, list):
            return [str(x) for x in items if x]
        return []

    async def update_client(self, inbound_id: int, client: dict[str, Any]) -> None:
        """Replace one existing client using the native 3x-ui updateClient API."""
        client_uuid = str(client.get("id") or "").strip()
        if inbound_id <= 0 or not client_uuid or not client.get("email"):
            raise ValueError("inbound_id and a complete client record are required")
        await self._ensure_login()
        settings = json.dumps({"clients": [client]}, separators=(",", ":"))
        await self._json_request(
            "POST",
            f"panel/api/inbounds/updateClient/{quote(client_uuid, safe='')}",
            json={"id": inbound_id, "settings": settings},
        )

    async def reset_client_traffic(self, inbound_id: int, email: str) -> None:
        """Reset a client's traffic counters through the core API."""
        if inbound_id <= 0 or not email:
            raise ValueError("inbound_id and email are required")
        await self._ensure_login()
        await self._json_request(
            "POST",
            f"panel/api/inbounds/{inbound_id}/resetClientTraffic/{quote(email, safe='')}",
        )


def adapter_configured() -> bool:
    return all(
        os.environ.get(key, "").strip()
        for key in ("XUI_BASE_URL", "XUI_USERNAME", "XUI_PASSWORD", "XUI_INBOUND_ID")
    )


def subscription_fetch_url(sub_id: str) -> str | None:
    """Build the private in-container URL used only to fetch core subscription data."""
    template = os.environ.get("XUI_SUB_FETCH_TEMPLATE", "").strip()
    if not template:
        return subscription_url(sub_id)
    if not template.startswith(("https://", "http://")) or "{sub_id}" not in template or not sub_id:
        raise XUIError("XUI_SUB_FETCH_TEMPLATE must be an absolute URL containing {sub_id}")
    return template.replace("{sub_id}", quote(sub_id, safe=""))


def subscription_url(sub_id: str) -> str | None:
    """Build a real 3x-ui subscription URL from an explicitly configured template."""
    template = os.environ.get("XUI_SUB_URL_TEMPLATE", "").strip()
    if not template or "{sub_id}" not in template or not sub_id:
        return None
    if not template.startswith(("https://", "http://")):
        raise XUIError("XUI_SUB_URL_TEMPLATE must be an absolute http(s) URL")
    return template.replace("{sub_id}", quote(sub_id, safe=""))
