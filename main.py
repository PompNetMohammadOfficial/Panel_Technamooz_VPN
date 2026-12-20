# main.py
# ══════════════════════════════════════════════════════════════════════════════
# POMP NET MOHAMMAD VPN Panel
# پنل فوق‌حرفه‌ای و بهینه‌سازی‌شده ساخت و مدیریت کانفیگ VLESS / Trojan / XHTTP
# Branded and maintained by POMP NET MOHAMMAD
# ══════════════════════════════════════════════════════════════════════════════

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import io
import json
import logging
import os
import secrets
import socket
import sys
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

import httpx
import uvicorn
from xui_adapter import XUIClient, XUIError, adapter_configured, subscription_url, subscription_fetch_url
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

if __name__ == "__main__":
    sys.modules.setdefault("main", sys.modules[__name__])

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] [POMP NET] %(message)s")
APP_NAME = "POMP NET MOHAMMAD"
APP_VERSION = "1.0.0.0"
logger = logging.getLogger("POMP_NET")
IRAN_TZ = ZoneInfo("Asia/Tehran")

app = FastAPI(title=f"{APP_NAME} v{APP_VERSION} stable", docs_url=None, redoc_url=None)
app.mount("/assets", StaticFiles(directory=str(Path(__file__).resolve().parent / "assets")), name="assets")

# ── Persistence ───────────────────────────────────────────────────────────────
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
DATA_FILE = DATA_DIR / "technamooz_state.json"
SECRET_FILE = DATA_DIR / "technamooz_secret.key"
SAVE_LOCK = asyncio.Lock()


def _load_or_create_secret() -> str:
    env_secret = os.environ.get("SECRET_KEY")
    if env_secret:
        return env_secret
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if SECRET_FILE.exists():
            existing = SECRET_FILE.read_text(encoding="utf-8").strip()
            if existing:
                os.chmod(SECRET_FILE, 0o600)
                return existing
        new_secret = secrets.token_urlsafe(32)
        tmp_secret = SECRET_FILE.with_suffix(".tmp")
        with open(tmp_secret, "w", encoding="utf-8") as handle:
            handle.write(new_secret)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_secret, 0o600)
        os.replace(tmp_secret, SECRET_FILE)
        return new_secret
    except Exception as e:
        logger.exception("Persistent SECRET_KEY could not be loaded or created; refusing startup")
        raise RuntimeError("Persistent SECRET_KEY is unavailable; refusing to start with an ephemeral key") from e


CONFIG = {
    "port": int(os.environ.get("PORT", 8000)),
    "secret": _load_or_create_secret(),
    "host": os.environ.get("RAILWAY_PUBLIC_DOMAIN", "localhost"),
}

TRUST_PROXY_HEADERS = os.environ.get("TRUST_PROXY_HEADERS", "false").lower() in {"1", "true", "yes"}
ALLOWED_PUBLIC_HOSTS = {x.strip().split(":", 1)[0].lower() for x in os.environ.get("ALLOWED_PUBLIC_HOSTS", "").split(",") if x.strip()}
_cors_origins = [x.strip() for x in os.environ.get("CORS_ORIGINS", "").split(",") if x.strip()] or ["*"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=_cors_origins != ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


async def load_state():
    """Load persisted state or fail startup; never silently replace unreadable user data."""
    global LINKS, AUTH, SUBS
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not DATA_FILE.exists():
        logger.info("No persisted state found; starting with a new state file")
        return

    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("state root must be a JSON object")

        loaded_links = data.get("links", {})
        loaded_subs = data.get("subs", {})
        loaded_telegram = data.get("telegram", {})
        if not isinstance(loaded_links, dict):
            raise ValueError("state.links must be an object")
        if not isinstance(loaded_subs, dict):
            raise ValueError("state.subs must be an object")
        if not isinstance(loaded_telegram, dict):
            raise ValueError("state.telegram must be an object")
        if any(not isinstance(item, dict) for item in loaded_links.values()):
            raise ValueError("each state.links entry must be an object")
        if any(not isinstance(item, dict) for item in loaded_subs.values()):
            raise ValueError("each state.subs entry must be an object")

        for item in loaded_links.values():
            if item.get("protocol") == "xhttp-stream-one":
                item["protocol"] = "xhttp-stream-up"

        LINKS.clear()
        LINKS.update(loaded_links)
        SUBS.clear()
        SUBS.update(loaded_subs)
        BOT_SETTINGS.update(loaded_telegram)
        # Keep the Telegram token outside JSON state and backups, in a private
        # file on the persistent volume. Environment configuration takes
        # precedence when present.
        token_file = DATA_DIR / "telegram_bot.token"
        stored_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        if not stored_token and token_file.exists():
            stored_token = token_file.read_text(encoding="utf-8").strip()
        BOT_SETTINGS["token"] = stored_token
        BOT_SETTINGS["enabled"] = bool(stored_token)
        if "password_hash" in data:
            AUTH["password_hash"] = data["password_hash"]
        if data.get("username"):
            AUTH["username"] = str(data["username"]).strip()
        logger.info(f"Loaded state: {len(LINKS)} links, {len(SUBS)} subs")
    except Exception as e:
        logger.exception("Persistent state could not be loaded; refusing startup to protect existing data")
        raise RuntimeError(
            "Persistent state is unreadable or invalid; refusing to start without risking data loss"
        ) from e


async def save_state():
    """Atomically persist state and propagate failures to callers."""
    async with SAVE_LOCK:
        tmp = DATA_FILE.with_suffix(".tmp")
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            data = {
                "links": dict(LINKS),
                "subs": dict(SUBS),
                "password_hash": AUTH["password_hash"],
                "username": AUTH["username"],
                "telegram": {**dict(BOT_SETTINGS), "token": ""},
                "saved_at": datetime.now().isoformat(),
            }
            serialized = json.dumps(data, ensure_ascii=False, indent=2)
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(serialized)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, DATA_FILE)
        except Exception as e:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            logger.exception("Persistent state could not be saved")
            raise RuntimeError("Persistent state could not be saved; operation was not confirmed") from e


# ── In-memory state ───────────────────────────────────────────────────────────
connections: dict = {}
stats = {
    "total_bytes": 0,
    "total_requests": 0,
    "total_errors": 0,
    "start_time": time.time(),
}
error_logs: deque = deque(maxlen=60)
activity_logs: deque = deque(maxlen=250)
hourly_traffic: dict = defaultdict(int)
http_client: httpx.AsyncClient | None = None

LINKS: dict = {}
LINKS_LOCK = asyncio.Lock()
SUBS: dict = {}
SUBS_LOCK = asyncio.Lock()

PROTOCOLS = ("vless-ws", "trojan-ws", "xhttp-packet-up", "xhttp-stream-up")
DEFAULT_PROTOCOL = "vless-ws"
FINGERPRINTS = ("chrome", "firefox", "safari", "ios", "android", "edge", "360", "qq", "random", "randomized")
DEFAULT_FINGERPRINT = "chrome"

DEFAULT_ALPN_BY_PROTOCOL = {
    "vless-ws": "http/1.1",
    "trojan-ws": "http/1.1",
    "xhttp-packet-up": "h2,http/1.1",
    "xhttp-stream-up": "h2,http/1.1",
}
DEFAULT_PORT = 443
MIN_PORT, MAX_PORT = 1, 65535
DEFAULT_SPEED_LIMIT = 0


def log_activity(kind: str, message: str, level: str = "info"):
    activity_logs.append({
        "kind": kind,
        "level": level,
        "message": message,
        "time": datetime.now().isoformat(),
    })


# ── Auth & Credentials ────────────────────────────────────────────────────────
SESSION_COOKIE = "technamooz_session"
SESSION_TTL = 60 * 60 * 24 * 365


def hash_password(pw: str) -> str:
    iterations = 310_000
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${digest.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    if not stored:
        return False
    if stored.startswith("pbkdf2_sha256$"):
        try:
            _, iterations, salt, expected = stored.split("$", 3)
            digest = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), int(iterations))
            return hmac.compare_digest(digest.hex(), expected)
        except (ValueError, TypeError):
            return False
    legacy = hashlib.sha256(f"{pw}{CONFIG['secret']}".encode()).hexdigest()
    return hmac.compare_digest(legacy, stored)


ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "").strip()
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
if not ADMIN_USERNAME or not ADMIN_PASSWORD:
    raise RuntimeError(
        "ADMIN_USERNAME and ADMIN_PASSWORD must be configured; refusing to start with default credentials"
    )

AUTH = {
    "username": ADMIN_USERNAME,
    "password_hash": hash_password(ADMIN_PASSWORD),
}

LOGIN_CAPTCHAS: dict[str, tuple[str, float]] = {}
BOT_SETTINGS = {
    "enabled": bool(os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()),
    "token": os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
    "admin_ids": os.environ.get("TELEGRAM_ADMIN_IDS", "").strip(),
}

SESSIONS: dict = {}
SESSIONS_LOCK = asyncio.Lock()
LOGIN_FAILURES: dict[str, list[float]] = defaultdict(list)
LOGIN_LOCK = asyncio.Lock()
LOGIN_WINDOW = 300
LOGIN_MAX_FAILURES = 8


async def login_rate_limited(ip: str) -> bool:
    now = time.time()
    async with LOGIN_LOCK:
        attempts = [t for t in LOGIN_FAILURES.get(ip, []) if now - t < LOGIN_WINDOW]
        LOGIN_FAILURES[ip] = attempts
        return len(attempts) >= LOGIN_MAX_FAILURES


async def record_login_failure(ip: str):
    async with LOGIN_LOCK:
        LOGIN_FAILURES.setdefault(ip, []).append(time.time())


async def create_session() -> str:
    token = secrets.token_urlsafe(32)
    async with SESSIONS_LOCK:
        SESSIONS[token] = time.time() + SESSION_TTL
    return token


async def is_valid_session(token: str | None) -> bool:
    if not token:
        return False
    async with SESSIONS_LOCK:
        exp = SESSIONS.get(token)
        if exp is None:
            return False
        if exp < time.time():
            SESSIONS.pop(token, None)
            return False
        return True


async def destroy_session(token: str | None):
    if not token:
        return
    async with SESSIONS_LOCK:
        SESSIONS.pop(token, None)


async def require_auth(request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    if not await is_valid_session(token):
        raise HTTPException(status_code=401, detail="Unauthorized")
    return token


# ── Startup & Shutdown ────────────────────────────────────────────────────────
@app.on_event("startup")
async def startup():
    global http_client
    http_client = httpx.AsyncClient(timeout=10.0)
    await load_state()
    await ensure_default_link()

    from xhttp_siz10 import ensure_reaper
    ensure_reaper()

    if BOT_SETTINGS.get("token"):
        try:
            from telegram_bot import start_bot
            asyncio.create_task(start_bot())
        except Exception as e:
            logger.warning(f"Could not start Telegram Bot: {e}")


@app.on_event("shutdown")
async def shutdown():
    global http_client
    if http_client:
        await http_client.aclose()
    try:
        from telegram_bot import stop_bot
        await stop_bot()
    except Exception:
        pass


# ── Helpers ───────────────────────────────────────────────────────────────────
def get_host(request: Request | None = None) -> str:
    configured = os.environ.get("RAILWAY_PUBLIC_DOMAIN") or CONFIG["host"]
    if request is not None:
        header_name = "x-forwarded-host" if TRUST_PROXY_HEADERS else "host"
        candidate = request.headers.get(header_name, "").split(",", 1)[0].strip().split(":", 1)[0].lower()
        if candidate:
            CONFIG["host"] = candidate
            return candidate
    return configured


def generate_uuid() -> str:
    h = secrets.token_hex(16)
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


def now_ir() -> datetime:
    return datetime.now(IRAN_TZ)


def generate_config_link(
    uuid: str,
    host: str,
    remark: str = "POMP NET MOHAMMAD",
    protocol: str = DEFAULT_PROTOCOL,
    fingerprint: str | None = None,
    alpn: str | None = None,
    port: int | None = None,
    clean_ip: str | None = None,
) -> str:
    fp = (fingerprint or DEFAULT_FINGERPRINT).strip() or DEFAULT_FINGERPRINT
    if fp not in FINGERPRINTS:
        fp = DEFAULT_FINGERPRINT
    alpn_val = (alpn or "").strip() or DEFAULT_ALPN_BY_PROTOCOL.get(protocol, "http/1.1")
    port_val = port or DEFAULT_PORT
    if not (MIN_PORT <= port_val <= MAX_PORT):
        port_val = DEFAULT_PORT

    server_host = (clean_ip or "").strip() or host

    if protocol == "trojan-ws":
        path = f"/ws/{uuid}"
        params = {
            "security": "tls",
            "type": "ws",
            "host": host,
            "path": path,
            "sni": host,
            "fp": fp,
            "alpn": alpn_val,
        }
        query = "&".join(f"{k}={quote(str(v))}" for k, v in params.items())
        return f"trojan://{uuid}@{server_host}:{port_val}?{query}#{quote(remark)}"

    elif protocol == "vless-ws":
        path = f"/ws/{uuid}"
        params = {
            "encryption": "none",
            "security": "tls",
            "type": "ws",
            "host": host,
            "path": path,
            "sni": host,
            "fp": fp,
            "alpn": alpn_val,
        }
        query = "&".join(f"{k}={quote(str(v))}" for k, v in params.items())
        return f"vless://{uuid}@{server_host}:{port_val}?{query}#{quote(remark)}"

    else:
        # XHTTP
        mode = protocol.replace("xhttp-", "")
        path = f"/xhttp-siz10/{mode}/{uuid}"
        params = {
            "encryption": "none",
            "security": "tls",
            "type": "xhttp",
            "mode": mode,
            "host": host,
            "path": path,
            "sni": host,
            "fp": fp,
            "alpn": alpn_val,
        }
        query = "&".join(f"{k}={quote(str(v))}" for k, v in params.items())
        return f"vless://{uuid}@{server_host}:{port_val}?{query}#{quote(remark)}"


def config_display_name(link: dict, protocol: str | None = None) -> str:
    """Build a real client-visible remark from stored plan metadata without changing UUIDs."""
    label = str(link.get("label") or "کانفیگ").strip()
    tier_value = str(
        link.get("plan") or link.get("tier") or link.get("package") or link.get("subscription_type") or ""
    ).strip().lower()
    premium_markers = ("premium", "پریمیوم", "طلایی", "gold", "vip+")
    label_lower = label.lower()
    is_premium = any(marker in tier_value or marker in label_lower for marker in premium_markers)
    tier = "PREMIUM" if is_premium else "VIP"
    proto = protocol or link.get("protocol", DEFAULT_PROTOCOL)
    proto_label = str(proto).upper().replace("-", " ")
    return f"❤️ POMP NET MOHAMMAD • {tier} | {label} | {proto_label}"


def vless_link_for_link(link: dict, uid: str, host: str) -> str:
    proto = link.get("protocol", DEFAULT_PROTOCOL)
    return generate_config_link(
        uid,
        host,
        remark=config_display_name(link),
        protocol=proto,
        fingerprint=link.get("fingerprint"),
        alpn=link.get("alpn"),
        port=link.get("port"),
        clean_ip=link.get("clean_ip"),
    )


def uptime() -> str:
    secs = int(time.time() - stats["start_time"])
    h, m, s = secs // 3600, (secs % 3600) // 60, secs % 60
    return f"{h:02d}:{m:02d}:{s:02d}"


def parse_size_to_bytes(value: float, unit: str) -> int:
    unit = unit.upper()
    if unit == "GB":
        return int(value * 1024 ** 3)
    if unit == "MB":
        return int(value * 1024 ** 2)
    return int(value)


def parse_speed_to_bytes(value: float, unit: str) -> int:
    unit = unit.upper()
    if unit in ("MBPS", "MBIT", "MB/S"):
        return int(value * 1024 * 1024 / 8)
    if unit in ("KBPS", "KBIT", "KB/S"):
        return int(value * 1024 / 8)
    return int(value)


def is_link_expired(link: dict) -> bool:
    exp = link.get("expires_at")
    if not exp:
        return False
    try:
        dt = datetime.fromisoformat(exp)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IRAN_TZ)
        return now_ir() > dt
    except Exception:
        return False


def is_link_allowed(link: dict | None) -> bool:
    if link is None or not link.get("active", True):
        return False
    if is_link_expired(link):
        return False
    lim = link.get("limit_bytes", 0)
    if lim > 0 and link.get("used_bytes", 0) >= lim:
        return False
    return True


def fmt_bytes(b: int) -> str:
    if b < 1024:
        return f"{b} B"
    if b < 1024 ** 2:
        return f"{b/1024:.1f} KB"
    if b < 1024 ** 3:
        return f"{b/1024**2:.2f} MB"
    return f"{b/1024**3:.2f} GB"


def unique_ips_for_uuid(uuid: str) -> set:
    from speed_limit import get_active_ips_for_uuid
    conn_ips = {c.get("ip") for c in connections.values() if c.get("uuid") == uuid and c.get("ip")}
    return conn_ips.union(get_active_ips_for_uuid(uuid))


def is_ip_allowed(link: dict | None, uuid: str, ip: str) -> bool:
    from speed_limit import is_ip_within_limit
    return is_ip_within_limit(link, uuid, ip)


def client_ip(request: Request) -> str:
    # Forwarded headers are attacker-controlled unless the deployment explicitly
    # confirms that requests arrive through a trusted reverse proxy.
    if TRUST_PROXY_HEADERS:
        cf_ip = request.headers.get("cf-connecting-ip")
        if cf_ip:
            try:
                return str(ipaddress.ip_address(cf_ip.strip()))
            except ValueError:
                pass
        fwd = request.headers.get("x-forwarded-for")
        if fwd:
            candidate = fwd.split(",", 1)[0].strip()
            try:
                return str(ipaddress.ip_address(candidate))
            except ValueError:
                pass
        real_ip = request.headers.get("x-real-ip")
        if real_ip:
            try:
                return str(ipaddress.ip_address(real_ip.strip()))
            except ValueError:
                pass
    return request.client.host if request.client else "unknown"


async def ensure_default_link():
    # Never create demo or phantom customer services at startup.
    # An empty core is represented as empty; real users come only from the
    # configured core API or an explicitly created local service.
    return


async def remove_link(uid: str) -> str | None:
    async with LINKS_LOCK:
        link = LINKS.pop(uid, None)
        if not link:
            return None
        label = link.get("label", uid[:8])
    from speed_limit import reset_bucket
    reset_bucket(uid)
    async with SUBS_LOCK:
        for sub in SUBS.values():
            if uid in sub.get("link_ids", []):
                sub["link_ids"].remove(uid)
    await save_state()
    log_activity("delete", f"کانفیگ «{label}» حذف شد", "warn")
    return label


async def create_sub_group(name: str, desc: str = "", password: str = "") -> tuple[str, dict]:
    sub_id = generate_uuid()
    uuid_key = secrets.token_urlsafe(16)
    sub = {
        "name": (name or "گروه جدید POMP NET").strip()[:60],
        "desc": (desc or "").strip()[:200],
        "password_hash": hash_password(password) if password else None,
        "uuid_key": uuid_key,
        "link_ids": [],
        "created_at": datetime.now().isoformat(),
    }
    async with SUBS_LOCK:
        SUBS[sub_id] = sub
    await save_state()
    log_activity("sub", f"گروه اشتراک «{sub['name']}» ساخته شد", "ok")
    return sub_id, sub


async def remove_sub_group(sub_id: str) -> str | None:
    async with SUBS_LOCK:
        sub = SUBS.pop(sub_id, None)
        if not sub:
            return None
    async with LINKS_LOCK:
        for link in LINKS.values():
            if link.get("sub_id") == sub_id:
                link["sub_id"] = None
    name = sub.get("name", sub_id[:8])
    await save_state()
    log_activity("sub", f"گروه اشتراک «{name}» حذف شد", "warn")
    return name


async def set_link_sub(uid: str, sub_id: str | None) -> bool:
    # Always acquire locks in the project-wide order: SUBS before LINKS.
    if sub_id is not None:
        async with SUBS_LOCK:
            if sub_id not in SUBS:
                return False
    async with LINKS_LOCK:
        link = LINKS.get(uid)
        if link is None:
            return False
        link["sub_id"] = sub_id
    async with SUBS_LOCK:
        for sid, s in SUBS.items():
            lids = s.setdefault("link_ids", [])
            if sid == sub_id:
                if uid not in lids:
                    lids.append(uid)
            elif uid in lids:
                lids.remove(uid)
    await save_state()
    return True


async def set_link_active(uid: str, active: bool) -> dict | None:
    async with LINKS_LOCK:
        link = LINKS.get(uid)
        if not link:
            return None
        link["active"] = bool(active)
        result = dict(link)
    await save_state()
    log_activity("link", f"وضعیت کانفیگ «{uid[:8]}» به {'فعال' if active else 'غیرفعال'} تغییر یافت", "ok")
    return result


# ── Subscription Formats Generators (Clash & Sing-box) ─────────────────────────
def generate_clash_meta_yaml(links_list: list[tuple[str, dict]], host: str, profile_name: str = "POMP NET MOHAMMAD") -> str:
    proxies_yaml = []
    proxy_names = []

    for uid, link in links_list:
        proto = link.get("protocol", "vless-ws")
        name = config_display_name(link, proto)
        proxy_names.append(name)
        server = (link.get("clean_ip") or "").strip() or host
        port = link.get("port") or 443
        fp = link.get("fingerprint") or "chrome"

        if proto == "trojan-ws":
            proxies_yaml.append(f"""  - name: "{name}"
    type: trojan
    server: {server}
    port: {port}
    password: "{uid}"
    udp: true
    sni: {host}
    client-fingerprint: {fp}
    network: ws
    ws-opts:
      path: "/ws/{uid}"
      headers:
        Host: {host}""")
        elif proto == "vless-ws":
            proxies_yaml.append(f"""  - name: "{name}"
    type: vless
    server: {server}
    port: {port}
    uuid: "{uid}"
    udp: true
    tls: true
    sni: {host}
    client-fingerprint: {fp}
    network: ws
    ws-opts:
      path: "/ws/{uid}"
      headers:
        Host: {host}""")
        else:
            # XHTTP
            mode = proto.replace("xhttp-", "")
            proxies_yaml.append(f"""  - name: "{name}"
    type: vless
    server: {server}
    port: {port}
    uuid: "{uid}"
    udp: true
    tls: true
    sni: {host}
    client-fingerprint: {fp}
    network: h2
    h2-opts:
      host:
        - {host}
      path: "/xhttp-siz10/{mode}/{uid}"
""")

    proxies_str = "\n".join(proxies_yaml) if proxies_yaml else "  []"
    quoted_names = "\n".join(f"      - \"{n}\"" for n in proxy_names)

    return f"""# Generated by POMP NET MOHAMMAD

port: 7890
socks-port: 7891
allow-lan: true
mode: rule
log-level: info
ipv6: false

proxies:
{proxies_str}

proxy-groups:
  - name: PROXIES
    type: select
    proxies:
      - AUTO-SELECT
      - FALLBACK
{quoted_names}

  - name: AUTO-SELECT
    type: url-test
    url: http://www.gstatic.com/generate_204
    interval: 300
    tolerance: 50
    proxies:
{quoted_names}

  - name: FALLBACK
    type: fallback
    url: http://www.gstatic.com/generate_204
    interval: 300
    proxies:
{quoted_names}

rules:
  - GEOIP,IR,DIRECT
  - DOMAIN-SUFFIX,ir,DIRECT
  - MATCH,PROXIES
"""


def generate_singbox_json(links_list: list[tuple[str, dict]], host: str) -> dict:
    outbounds = []
    tags = []

    for uid, link in links_list:
        proto = link.get("protocol", "vless-ws")
        tag = config_display_name(link, proto)
        tags.append(tag)
        server = (link.get("clean_ip") or "").strip() or host
        port = link.get("port") or 443
        fp = link.get("fingerprint") or "chrome"

        if proto == "trojan-ws":
            outbounds.append({
                "type": "trojan",
                "tag": tag,
                "server": server,
                "server_port": port,
                "password": uid,
                "tls": {
                    "enabled": True,
                    "server_name": host,
                    "utls": {"enabled": True, "fingerprint": fp},
                },
                "transport": {
                    "type": "ws",
                    "path": f"/ws/{uid}",
                    "headers": {"Host": host},
                },
            })
        else:
            if proto == "vless-ws":
                transport = {
                    "type": "ws",
                    "path": f"/ws/{uid}",
                    "headers": {"Host": host},
                }
            else:
                mode = proto.replace("xhttp-", "")
                transport = {
                    "type": "http",
                    "host": [host],
                    "path": f"/xhttp-siz10/{mode}/{uid}",
                    "method": "POST",
                }
            outbounds.append({
                "type": "vless",
                "tag": tag,
                "server": server,
                "server_port": port,
                "uuid": uid,
                "tls": {
                    "enabled": True,
                    "server_name": host,
                    "utls": {"enabled": True, "fingerprint": fp},
                },
                "transport": transport,
            })

    if not tags:
        tags = ["direct"]

    return {
        "version": 1,
        "outbounds": [
            {
                "type": "selector",
                "tag": "select",
                "outbounds": ["auto"] + tags,
            },
            {
                "type": "urltest",
                "tag": "auto",
                "outbounds": tags,
                "url": "https://www.gstatic.com/generate_204",
                "interval": "3m",
            },
        ] + outbounds + [{"type": "direct", "tag": "direct"}],
        "route": {
            "rules": [
                {"geoip": ["ir"], "outbound": "direct"},
                {"geosite": ["ir"], "outbound": "direct"},
            ]
        },
    }


# ── Basic Endpoints ───────────────────────────────────────────────────────────
@app.get("/")
async def root():
    return RedirectResponse(url="/dashboard")


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "app": APP_NAME,
        "version": APP_VERSION,
        "team": "POMP NET MOHAMMAD",
        "manager": "POMP NET",
    }

@app.get("/ready")
async def readiness():
    """Deployment readiness: persistent storage and the configured live 3x-ui core."""
    if not adapter_configured():
        return JSONResponse(status_code=503, content={
            "status": "not_ready", "app": APP_NAME,
            "reason": "core_not_configured",
        })
    probe = DATA_DIR / f".pomp-net-ready-{secrets.token_hex(8)}"
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(probe, "xb") as handle:
            handle.write(b"ok")
            handle.flush()
            os.fsync(handle.fileno())
        probe.unlink(missing_ok=True)
    except OSError:
        probe.unlink(missing_ok=True)
        return JSONResponse(status_code=503, content={
            "status": "not_ready", "app": APP_NAME,
            "reason": "persistent_storage_not_writable",
        })

    client = None
    try:
        inbound_id = _core_inbound_id()
        client = XUIClient.from_env()
        inbounds = await client.list_inbounds()
        if not any(int(item.get("id", 0) or 0) == inbound_id for item in inbounds):
            return JSONResponse(status_code=503, content={
                "status": "not_ready", "app": APP_NAME,
                "reason": "configured_inbound_not_found",
            })
        sub_template = os.environ.get("XUI_SUB_URL_TEMPLATE", "").strip()
        if not sub_template or "{sub_id}" not in sub_template or not sub_template.startswith(("https://", "http://")):
            return JSONResponse(status_code=503, content={
                "status": "not_ready", "app": APP_NAME,
                "reason": "public_subscription_template_not_configured",
            })
        protocol_network = {
            "vless-ws": ("vless", "ws"),
            "xhttp-stream-up": ("vless", "xhttp"),
            "trojan-ws": ("trojan", "ws"),
        }
        wanted_protocol = os.environ.get("POMP_CORE_PROTOCOL", "vless-ws")
        wanted = protocol_network.get(wanted_protocol)
        matching = any(
            str(item.get("protocol") or "") == wanted[0]
            and bool(item.get("enable", False))
            and str((json.loads(item.get("streamSettings") or "{}")).get("network") or "") == wanted[1]
            for item in inbounds
        ) if wanted else False
        if not matching:
            return JSONResponse(status_code=503, content={
                "status": "not_ready", "app": APP_NAME,
                "reason": "no_enabled_inbound_for_default_protocol",
            })
        return {
            "status": "ready", "app": APP_NAME,
            "core": "connected", "inbound_id": inbound_id,
            "protocol": wanted_protocol, "subscription_template": "configured",
            "storage": "writable",
        }
    except Exception as exc:
        logger.warning("Readiness check failed: %s", exc)
        return JSONResponse(status_code=503, content={
            "status": "not_ready", "app": APP_NAME,
            "reason": "core_connection_failed",
        })
    finally:
        if client is not None:
            await client.close()


@app.get("/api/system")
async def system_info(_=Depends(require_auth)):
    # The dashboard system card must use live core telemetry, never local Jinx counters.
    return await core_system_info(_)


# ── Backup / Restore ──────────────────────────────────────────────────────────
@app.get("/api/backup")
async def download_backup(_=Depends(require_auth)):
    async with LINKS_LOCK, SUBS_LOCK:
        data = {
            "version": APP_VERSION,
            "exported_at": datetime.now().isoformat(),
            "links": dict(LINKS),
            "subs": dict(SUBS),
            "telegram": {**dict(BOT_SETTINGS), "token": ""},
            "author": "POMP NET MOHAMMAD",
        }
    content = json.dumps(data, ensure_ascii=False, indent=2)
    filename = f"pompnet_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    return Response(
        content=content,
        media_type="application/json",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@app.post("/api/restore")
async def restore_backup(request: Request, _=Depends(require_auth)):
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="فرمت فایل بکاپ نامعتبر است")
    new_links = body.get("links", {})
    new_subs = body.get("subs", {})
    if not isinstance(new_links, dict) or not isinstance(new_subs, dict):
        raise HTTPException(status_code=400, detail="فرمت فایل بکاپ نامعتبر است")
    if any(not isinstance(key, str) or not isinstance(value, dict) for key, value in new_links.items()):
        raise HTTPException(status_code=400, detail="ساختار سرویس‌های بکاپ نامعتبر است")
    if any(not isinstance(key, str) or not isinstance(value, dict) for key, value in new_subs.items()):
        raise HTTPException(status_code=400, detail="ساختار گروه‌های بکاپ نامعتبر است")
    for group in new_subs.values():
        if not isinstance(group.get("link_ids", []), list):
            raise HTTPException(status_code=400, detail="فهرست اعضای گروه در بکاپ نامعتبر است")

    # Persist a rollback copy before replacing in-memory state. If this fails,
    # no live state is changed.
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if DATA_FILE.exists():
            rollback = DATA_DIR / f"pre_restore_{int(time.time())}.json"
            rollback.write_bytes(DATA_FILE.read_bytes())
            os.chmod(rollback, 0o600)
    except OSError as exc:
        raise HTTPException(status_code=500, detail="تهیه نسخه پشتیبان پیش از بازیابی ناموفق بود") from exc

    async with LINKS_LOCK, SUBS_LOCK:
        previous_links, previous_subs = dict(LINKS), dict(SUBS)
        previous_bot = dict(BOT_SETTINGS)
        LINKS.clear()
        LINKS.update(new_links)
        SUBS.clear()
        SUBS.update(new_subs)
        if isinstance(body.get("telegram"), dict):
            imported_telegram = dict(body["telegram"])
            imported_telegram.pop("token", None)
            BOT_SETTINGS.update(imported_telegram)
        try:
            await save_state()
        except Exception:
            LINKS.clear(); LINKS.update(previous_links)
            SUBS.clear(); SUBS.update(previous_subs)
            BOT_SETTINGS.clear(); BOT_SETTINGS.update(previous_bot)
            raise
    log_activity("restore", f"بکاپ بازیابی شد: {len(LINKS)} کانفیگ و {len(SUBS)} گروه", "ok")
    return {"ok": True, "links_restored": len(LINKS), "subs_restored": len(SUBS)}



# ── POMP NET core-backed management (registered before legacy compatibility routes) ──
# The configured 3x-ui inbound is the sole source of truth for client UUIDs,
# enablement, quotas, expiry and subscription tokens. Jinx state stores group
# metadata only; legacy local client records are retained for backup/rollback.
def _core_inbound_id() -> int:
    try:
        value = int(os.environ.get("XUI_INBOUND_ID", ""))
    except (TypeError, ValueError):
        value = 0
    if value <= 0 or not adapter_configured():
        raise HTTPException(status_code=503, detail="اتصال هستهٔ اصلی تنظیم نشده است")
    return value


async def _core_snapshot():
    """Read clients from every inbound; keep the configured inbound for new client creation."""
    inbound_id = _core_inbound_id()
    client = XUIClient.from_env()
    try:
        inbounds = await client.list_inbounds()
        selected = next((x for x in inbounds if int(x.get("id", 0) or 0) == inbound_id), None)
        if selected is None:
            raise HTTPException(status_code=404, detail="ورودی پیش‌فرض هسته پیدا نشد")
        merged = {}
        for inbound_item in inbounds:
            current_id = int(inbound_item.get("id", 0) or 0)
            raw_settings = inbound_item.get("settings") or "{}"
            try:
                settings = raw_settings if isinstance(raw_settings, dict) else json.loads(raw_settings)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=502, detail=f"تنظیمات ورودی {current_id} نامعتبر است") from exc
            rows = settings.get("clients", []) if isinstance(settings, dict) else []
            if not isinstance(rows, list):
                raise HTTPException(status_code=502, detail=f"فهرست کاربران ورودی {current_id} نامعتبر است")
            try:
                stream = json.loads(inbound_item.get("streamSettings") or "{}")
            except (TypeError, ValueError):
                stream = {}
            network = str(stream.get("network") or "")
            protocol = str(inbound_item.get("protocol") or "")
            public_port = int(inbound_item.get("port", 0) or 0)
            proxies = stream.get("externalProxy") or []
            if proxies and isinstance(proxies[0], dict):
                public_port = int(proxies[0].get("port") or public_port or 443)
            pomp_protocol = (
                "vless-ws" if protocol == "vless" and network == "ws" else
                "xhttp-stream-up" if protocol == "vless" and network == "xhttp" else
                "trojan-ws" if protocol == "trojan" and network == "ws" else
                f"{protocol}-{network}".strip("-")
            )
            for source in rows:
                if not isinstance(source, dict) or not source.get("id"):
                    continue
                uid = str(source["id"])
                if uid not in merged:
                    row = dict(source)
                    row["_inbound_ids"] = [current_id]
                    row["_inbound_protocol"] = protocol
                    row["_inbound_network"] = network
                    row["_pomp_protocol"] = pomp_protocol
                    row["_public_port"] = public_port or 443
                    merged[uid] = row
                else:
                    if current_id not in merged[uid]["_inbound_ids"]:
                        merged[uid]["_inbound_ids"].append(current_id)
        selected["_all_inbounds"] = inbounds
        return client, inbound_id, selected, list(merged.values())
    except Exception:
        await client.close()
        raise


def _core_target_inbound_ids(row: dict, fallback: int) -> list[int]:
    values = row.get("_inbound_ids") or [fallback]
    result = []
    for value in values:
        try:
            parsed = int(value)
            if parsed > 0 and parsed not in result:
                result.append(parsed)
        except (TypeError, ValueError):
            continue
    return result or [fallback]


def _core_native_client(row: dict) -> dict:
    return {key: value for key, value in row.items() if not key.startswith("_")}


def _core_expiry_text(ms: int) -> str | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, IRAN_TZ).isoformat()


async def _core_traffic(client: XUIClient, row: dict) -> dict:
    email = str(row.get("email") or "")
    if not email:
        return {"used_bytes": 0, "upload_bytes": 0, "download_bytes": 0, "traffic_known": False}
    try:
        record = await client.client_traffic(email)
        up = max(0, int(record.get("up", 0) or 0))
        down = max(0, int(record.get("down", 0) or 0))
        return {"used_bytes": up + down, "upload_bytes": up, "download_bytes": down, "traffic_known": True}
    except (XUIError, ValueError, TypeError):
        return {"used_bytes": 0, "upload_bytes": 0, "download_bytes": 0, "traffic_known": False}


async def _core_traffic_map(client: XUIClient, rows: list[dict]) -> dict[str, dict]:
    result = {}
    for row in rows:
        uid = str(row.get("id") or "")
        result[uid] = await _core_traffic(client, row)
    return result


def _core_link_view(client: dict, meta: dict | None, request: Request, traffic: dict | None = None) -> dict:
    uid = str(client.get("id") or "")
    meta = meta or {}
    total = int(client.get("totalGB", 0) or 0)
    expiry = int(client.get("expiryTime", 0) or 0)
    sub = subscription_url(str(client.get("subId") or ""))
    host = get_host(request)
    label = str(meta.get("label") or client.get("email") or "POMP NET MOHAMMAD")
    view = {
        **meta, "uuid": uid, "label": label,
        "active": bool(client.get("enable", False)),
        "protocol": str(client.get("_pomp_protocol") or os.environ.get("POMP_CORE_PROTOCOL", "vless-ws")),
        "port": int(client.get("_public_port") or os.environ.get("POMP_CORE_PORT", "443") or 443),
        "expired": bool(expiry and expiry <= int(time.time() * 1000)),
        "expires_at": _core_expiry_text(expiry),
        "limit_bytes": total, "used_bytes": int((traffic or {}).get("used_bytes", 0) or 0),
        "upload_bytes": int((traffic or {}).get("upload_bytes", 0) or 0),
        "download_bytes": int((traffic or {}).get("download_bytes", 0) or 0),
        "traffic_known": bool((traffic or {}).get("traffic_known", False)),
        "used_fmt": fmt_bytes(int((traffic or {}).get("used_bytes", 0) or 0)) if (traffic or {}).get("traffic_known") else "نامشخص",
        "ip_limit": int(client.get("limitIp", 0) or 0),
        "connected_ips": None, "speed_limit_supported": False, "fingerprint": None,
        "email": client.get("email"), "sub_id": client.get("subId") or "",
        "subscription_url": sub, "sub_url": sub,
        "vless_link": sub, "clash_url": None, "singbox_url": None,
        "core": "3x-ui",
    }
    return view


async def _core_fetch_subscription(sub_ids: list[str]) -> str:
    urls = [subscription_url(x) for x in sub_ids if x]
    if not urls or any(not x for x in urls):
        raise HTTPException(status_code=503, detail="لینک اشتراک واقعی هسته تنظیم نشده است")
    # Only configured subscription URLs are fetched; no user-controlled URL is accepted.
    chunks = []
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as session:
            for sub_id in sub_ids:
                url = subscription_fetch_url(sub_id)
                if not url:
                    continue
                response = await session.get(url, headers={"Host": os.environ.get("XUI_SUB_FETCH_HOST", os.environ.get("RAILWAY_PUBLIC_DOMAIN", ""))})
                response.raise_for_status()
                raw = response.text.strip()
                try:
                    decoded = base64.b64decode(raw + "=" * (-len(raw) % 4), validate=False).decode()
                    if "://" in decoded:
                        raw = decoded
                except Exception:
                    pass
                chunks.extend(line.strip() for line in raw.splitlines() if "://" in line)
    except httpx.HTTPError as exc:
        logger.warning("Core subscription fetch failed: %s", exc)
        raise HTTPException(status_code=502, detail="دریافت اشتراک از هسته ناموفق بود") from exc
    if not chunks:
        raise HTTPException(status_code=502, detail="هسته اشتراک معتبر برنگرداند")
    return base64.b64encode("\n".join(chunks).encode()).decode()


@app.get("/sub/{uuid}")
@app.get("/sub/{uuid}/clash")
@app.get("/sub/{uuid}/singbox")
async def core_subscription_single(uuid: str, request: Request):
    client, inbound_id, inbound, clients = await _core_snapshot()
    try:
        item = next((x for x in clients if str(x.get("id")) == uuid), None)
        if not item or not item.get("enable", False):
            raise HTTPException(status_code=404, detail="سرویس فعال در هسته پیدا نشد")
        if request.url.path.endswith(("/clash", "/singbox")) or request.query_params.get("format") in {"clash", "singbox"}:
            raise HTTPException(status_code=501, detail="این خروجی هنوز از هستهٔ واقعی پشتیبانی نمی‌شود")
        payload = await _core_fetch_subscription([str(item.get("subId") or "")])
        return Response(payload, media_type="text/plain", headers={
            "profile-title": quote(str(item.get("email") or "POMP NET MOHAMMAD")),
            "profile-update-interval": "12",
            "support-url": os.environ.get("SUPPORT_URL", ""),
        })
    finally:
        await client.close()


@app.get("/sub-group/{uuid_key}")
@app.get("/sub-group/{uuid_key}/clash")
@app.get("/sub-group/{uuid_key}/singbox")
async def core_subscription_group(uuid_key: str, request: Request):
    async with SUBS_LOCK:
        group = next((dict(x) for x in SUBS.values() if x.get("uuid_key") == uuid_key), None)
    if not group:
        raise HTTPException(status_code=404, detail="گروه اشتراک پیدا نشد")
    if group.get("password_hash") and not verify_password(request.query_params.get("pw", ""), group["password_hash"]):
        raise HTTPException(status_code=403, detail="رمز اشتراک نادرست است")
    if request.url.path.endswith(("/clash", "/singbox")) or request.query_params.get("format") in {"clash", "singbox"}:
        raise HTTPException(status_code=501, detail="این فرمت هنوز به خروجی واقعی هسته متصل نشده است")
    client, inbound_id, inbound, clients = await _core_snapshot()
    try:
        wanted = set(str(x) for x in group.get("link_ids", []))
        sub_ids = [str(x.get("subId") or "") for x in clients if str(x.get("id")) in wanted and x.get("enable", False)]
        payload = await _core_fetch_subscription(sub_ids)
        return Response(payload, media_type="text/plain", headers={"profile-title": quote(group.get("name", "POMP NET MOHAMMAD"))})
    finally:
        await client.close()


@app.get("/sub-all")
async def core_subscription_all(request: Request, _=Depends(require_auth)):
    client, inbound_id, inbound, clients = await _core_snapshot()
    try:
        ids = [str(x.get("subId") or "") for x in clients if x.get("enable", False)]
        payload = await _core_fetch_subscription(ids)
        return Response(payload, media_type="text/plain")
    finally:
        await client.close()


@app.post("/api/links")
async def core_create_link(request: Request, _=Depends(require_auth)):
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="بدنه درخواست نامعتبر است")
    client, inbound_id, inbound, existing = await _core_snapshot()
    uid = generate_uuid()
    email = "pomp-" + uid[:8]
    label = str(body.get("label") or "POMP NET MOHAMMAD VIP").strip()[:64]
    if not label:
        await client.close()
        raise HTTPException(status_code=422, detail="نام سرویس الزامی است")
    created_core_client = False
    try:
        requested_protocol = str(body.get("protocol") or os.environ.get("POMP_CORE_PROTOCOL", "vless-ws"))
        protocol_network = {
            "vless-ws": ("vless", "ws"),
            "xhttp-stream-up": ("vless", "xhttp"),
            "trojan-ws": ("trojan", "ws"),
        }
        target = protocol_network.get(requested_protocol)
        if not target:
            raise HTTPException(status_code=409, detail="پروتکل انتخاب‌شده در هستهٔ اصلی پشتیبانی نمی‌شود")
        target_inbound = next((
            item for item in inbound.get("_all_inbounds", [])
            if str(item.get("protocol") or "") == target[0]
            and str((json.loads(item.get("streamSettings") or "{}")).get("network") or "") == target[1]
            and bool(item.get("enable", False))
        ), None)
        if target_inbound is None:
            raise HTTPException(status_code=409, detail="برای این پروتکل Inbound فعال و واقعی در هسته پیدا نشد")
        inbound_id = int(target_inbound.get("id", 0) or 0)
        if inbound_id <= 0:
            raise HTTPException(status_code=409, detail="شناسهٔ Inbound انتخاب‌شده معتبر نیست")
        target_stream = json.loads(target_inbound.get("streamSettings") or "{}")
        target_external = target_stream.get("externalProxy") or []
        target_public_port = int((target_external[0].get("port") if target_external and isinstance(target_external[0], dict) else 0) or 443)
        limit_value = max(0, float(body.get("limit_value", body.get("total_gb", 0)) or 0))
        limit_unit = str(body.get("limit_unit", "GB") or "GB")
        total_bytes = parse_size_to_bytes(limit_value, limit_unit)
        if float(body.get("speed_limit_value", 0) or 0) > 0:
            raise HTTPException(status_code=501, detail="محدودیت سرعت اختصاصی هنوز در API هستهٔ اصلی پشتیبانی نمی‌شود")
        expiry_days = max(0, int(float(body.get("expires_days", 0) or 0)))
        expiry_ms = int((time.time() + expiry_days * 86400) * 1000) if expiry_days else 0
        group_id = str(body.get("sub_id") or "").strip()
        if group_id:
            async with SUBS_LOCK:
                if group_id not in SUBS:
                    raise HTTPException(status_code=404, detail="گروه اشتراک انتخاب‌شده پیدا نشد")
        sub_id = secrets.token_urlsafe(12)
        sub_url = subscription_url(sub_id)
        if not sub_url:
            raise HTTPException(status_code=503, detail="XUI_SUB_URL_TEMPLATE تنظیم نشده است")
        await client.add_client(
            inbound_id, client_uuid=uid, email=email, total_bytes=total_bytes,
            expiry_time_ms=expiry_ms, limit_ip=max(0, int(body.get("ip_limit", 0) or 0)),
            flow=str(body.get("flow") or ""), sub_id=sub_id,
        )
        created_core_client = True
        metadata = {
            "label": label, "note": str(body.get("note") or "")[:500],
            "plan": str(body.get("plan") or "vip"), "created_at": datetime.now().isoformat(),
        }
        async with LINKS_LOCK:
            LINKS[uid] = metadata
        if group_id:
            async with SUBS_LOCK:
                # The group was validated before core creation; keep group membership metadata persistent.
                SUBS[group_id].setdefault("link_ids", []).append(uid)
        await save_state()
        log_activity("create", f"سرویس {label} در هسته اصلی ساخته شد", "ok")
        traffic = await _core_traffic(client, {"id": uid, "email": email})
        return {"uuid": uid, "link": _core_link_view(
            {"id": uid, "email": email, "enable": True, "totalGB": total_bytes,
             "expiryTime": expiry_ms, "limitIp": int(body.get("ip_limit", 0) or 0), "subId": sub_id,
             "_pomp_protocol": requested_protocol, "_public_port": target_public_port},
            metadata, request, traffic), "sub_url": sub_url, "subscription_url": sub_url}
    except HTTPException:
        if created_core_client:
            try:
                await client.delete_client(inbound_id, uid)
            except Exception:
                logger.exception("Could not roll back core client after local create failure: %s", uid)
            async with LINKS_LOCK:
                LINKS.pop(uid, None)
            if group_id:
                async with SUBS_LOCK:
                    if group_id in SUBS:
                        SUBS[group_id]["link_ids"] = [x for x in SUBS[group_id].get("link_ids", []) if x != uid]
        raise
    except (XUIError, ValueError, RuntimeError) as exc:
        if created_core_client:
            try:
                await client.delete_client(inbound_id, uid)
            except Exception:
                logger.exception("Could not roll back core client after create failure: %s", uid)
            async with LINKS_LOCK:
                LINKS.pop(uid, None)
            if group_id:
                async with SUBS_LOCK:
                    if group_id in SUBS:
                        SUBS[group_id]["link_ids"] = [x for x in SUBS[group_id].get("link_ids", []) if x != uid]
        logger.warning("Core-backed link create failed: %s", exc)
        raise HTTPException(status_code=502, detail="هسته ساخت سرویس را تأیید نکرد") from exc
    finally:
        await client.close()


@app.get("/api/links")
async def core_list_links(request: Request, _=Depends(require_auth)):
    client, inbound_id, inbound, clients = await _core_snapshot()
    try:
        async with LINKS_LOCK:
            metadata = {k: dict(v) for k, v in LINKS.items()}
        traffic = await _core_traffic_map(client, clients)
        result = [_core_link_view(row, metadata.get(str(row.get("id"))), request, traffic.get(str(row.get("id")))) for row in clients]
        return {"links": result, "source": "core"}
    finally:
        await client.close()


@app.patch("/api/links/{uid}")
async def core_update_link(uid: str, request: Request, _=Depends(require_auth)):
    body = await request.json()
    client, inbound_id, inbound, clients = await _core_snapshot()
    try:
        row = next((dict(x) for x in clients if str(x.get("id")) == uid), None)
        if row is None:
            raise HTTPException(status_code=404, detail="سرویس در هسته پیدا نشد")
        core_fields = {}
        if "active" in body: core_fields["enable"] = bool(body["active"])
        if "limit_value" in body:
            value = max(0, int(float(body["limit_value"] or 0)))
            unit = str(body.get("limit_unit", "GB")).upper()
            core_fields["totalGB"] = value * (1024**3 if unit == "GB" else 1024**2 if unit == "MB" else 1)
        if "expires_days" in body:
            days = max(0, int(float(body["expires_days"] or 0)))
            core_fields["expiryTime"] = int((time.time() + days * 86400) * 1000) if days else 0
        if "ip_limit" in body: core_fields["limitIp"] = max(0, int(body["ip_limit"] or 0))
        if core_fields:
            row.update(core_fields)
            await asyncio.gather(*(client.update_client(target_id, _core_native_client(row)) for target_id in _core_target_inbound_ids(row, inbound_id)))
        if body.get("reset_usage"):
            await asyncio.gather(*(client.reset_client_traffic(target_id, str(row.get("email") or "")) for target_id in _core_target_inbound_ids(row, inbound_id)))
        async with LINKS_LOCK:
            meta = LINKS.setdefault(uid, {})
            for key in ("label", "note", "plan"):
                if key in body: meta[key] = str(body[key])[:500]
        await save_state()
        traffic = await _core_traffic(client, row)
        return {"ok": True, "link": _core_link_view(row, LINKS.get(uid), request, traffic)}
    except (XUIError, ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=502, detail="هسته ویرایش سرویس را تأیید نکرد") from exc
    finally:
        await client.close()


@app.post("/api/links/{uid}/renew")
async def core_renew_link(uid: str, request: Request, _=Depends(require_auth)):
    body = await request.json() if request.headers.get("content-type", "").split(";", 1)[0].lower() == "application/json" else {}
    days = max(1, int(body.get("days", 30) or 30))
    client, inbound_id, inbound, clients = await _core_snapshot()
    try:
        row = next((dict(x) for x in clients if str(x.get("id")) == uid), None)
        if row is None:
            raise HTTPException(status_code=404, detail="سرویس پیدا نشد")
        base = max(int(row.get("expiryTime", 0) or 0), int(time.time() * 1000))
        row["expiryTime"] = base + days * 86400 * 1000
        row["enable"] = True
        target_ids = _core_target_inbound_ids(row, inbound_id)
        await asyncio.gather(*(client.update_client(target_id, _core_native_client(row)) for target_id in target_ids))
        if body.get("reset_usage"):
            await asyncio.gather(*(client.reset_client_traffic(target_id, str(row.get("email") or "")) for target_id in target_ids))
        return {"ok": True, "expires_at": _core_expiry_text(row["expiryTime"]), "source": "core"}
    except (XUIError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="تمدید در هسته تأیید نشد") from exc
    finally:
        await client.close()


@app.post("/api/links/{uid}/reset")
async def core_reset_link(uid: str, _=Depends(require_auth)):
    client, inbound_id, inbound, clients = await _core_snapshot()
    try:
        row = next((x for x in clients if str(x.get("id")) == uid), None)
        if row is None:
            raise HTTPException(status_code=404, detail="سرویس پیدا نشد")
        target_ids = _core_target_inbound_ids(row, inbound_id)
        await asyncio.gather(*(client.reset_client_traffic(target_id, str(row.get("email") or "")) for target_id in target_ids))
        return {"ok": True, "source": "core", "inbound_ids": target_ids}
    except XUIError as exc:
        raise HTTPException(status_code=502, detail="صفرکردن مصرف در هسته تأیید نشد") from exc
    finally:
        await client.close()


@app.delete("/api/links/{uid}")
async def core_delete_link(uid: str, _=Depends(require_auth)):
    client, inbound_id, inbound, clients = await _core_snapshot()
    try:
        if not any(str(x.get("id")) == uid for x in clients):
            raise HTTPException(status_code=404, detail="سرویس در هسته پیدا نشد")
        await asyncio.gather(*(client.delete_client(target_id, uid) for target_id in _core_target_inbound_ids(next(x for x in clients if str(x.get("id")) == uid), inbound_id)))
        async with LINKS_LOCK: LINKS.pop(uid, None)
        async with SUBS_LOCK:
            for group in SUBS.values():
                group["link_ids"] = [x for x in group.get("link_ids", []) if x != uid]
        await save_state()
        return {"ok": True, "source": "core"}
    except XUIError as exc:
        raise HTTPException(status_code=502, detail="حذف در هسته تأیید نشد") from exc
    finally:
        await client.close()


@app.get("/api/links/export")
async def core_export_links(request: Request, _=Depends(require_auth)):
    client, inbound_id, inbound, clients = await _core_snapshot()
    try:
        urls = [subscription_url(str(x.get("subId") or "")) for x in clients if x.get("enable", False)]
        return {"count": len([x for x in urls if x]), "links": [x for x in urls if x], "source": "core"}
    finally:
        await client.close()


@app.post("/api/subs")
async def core_create_sub(request: Request, _=Depends(require_auth)):
    body = await request.json()
    name = str(body.get("name") or "گروه POMP NET").strip()[:60]
    desc = str(body.get("desc") or "").strip()[:200]
    password = str(body.get("password") or "").strip()
    sid, group = await create_sub_group(name=name, desc=desc, password=password)
    return {"ok": True, "sub_id": sid, "uuid_key": group["uuid_key"]}


@app.get("/api/subs")
async def core_list_subs(request: Request, _=Depends(require_auth)):
    client, inbound_id, inbound, clients = await _core_snapshot()
    try:
        live = {str(x.get("id")): x for x in clients}
        async with SUBS_LOCK: groups = [(k, dict(v)) for k, v in SUBS.items()]
        traffic = await _core_traffic_map(client, clients)
        host = get_host(request)
        output = []
        for sid, group in groups:
            ids = [x for x in group.get("link_ids", []) if x in live]
            safe = dict(group); safe.pop("password_hash", None)
            known = [traffic.get(x, {}) for x in ids]
            all_known = all(x.get("traffic_known") for x in known)
            total_used = sum(int(x.get("used_bytes", 0) or 0) for x in known)
            safe.update({"sub_id": sid, "has_password": bool(group.get("password_hash")),
                "public_url": f"https://{host}/p/{group.get('uuid_key')}",
                "sub_url": f"https://{host}/sub-group/{group.get('uuid_key')}",
                "links_count": len(ids),
                "active_count": sum(1 for x in ids if live[x].get("enable", False)),
                "total_used_fmt": fmt_bytes(total_used) if all_known else "نامشخص"})
            output.append(safe)
        return {"subs": output, "source": "core"}
    finally:
        await client.close()


@app.patch("/api/subs/{sub_id}")
async def core_patch_sub(sub_id: str, request: Request, _=Depends(require_auth)):
    body = await request.json()
    client, inbound_id, inbound, clients = await _core_snapshot()
    try:
        live_ids = {str(x.get("id")) for x in clients}
        requested = list(dict.fromkeys(str(x) for x in body.get("link_ids", []))) if "link_ids" in body else None
        if requested is not None and any(x not in live_ids for x in requested):
            raise HTTPException(status_code=400, detail="گروه فقط می‌تواند سرویس‌های موجود در هسته را داشته باشد")
        async with SUBS_LOCK:
            group = SUBS.get(sub_id)
            if not group: raise HTTPException(status_code=404, detail="گروه پیدا نشد")
            for key, limit in (("name", 60), ("desc", 200)):
                if key in body: group[key] = str(body[key]).strip()[:limit]
            if requested is not None: group["link_ids"] = requested
        await save_state()
        return {"ok": True, "sub": {k:v for k,v in group.items() if k != "password_hash"}}
    finally:
        await client.close()


@app.post("/api/subs/{sub_id}/links")
async def core_assign_link_to_sub(sub_id: str, request: Request, _=Depends(require_auth)):
    body = await request.json()
    uid = str(body.get("link_id") or "")
    action = body.get("action", "add")
    client, inbound_id, inbound, clients = await _core_snapshot()
    try:
        if not any(str(x.get("id")) == uid for x in clients):
            raise HTTPException(status_code=404, detail="سرویس واقعی در هسته پیدا نشد")
        async with SUBS_LOCK:
            group = SUBS.get(sub_id)
            if not group: raise HTTPException(status_code=404, detail="گروه پیدا نشد")
            ids = group.setdefault("link_ids", [])
            if action == "add" and uid not in ids: ids.append(uid)
            elif action == "remove" and uid in ids: ids.remove(uid)
        await save_state()
        return {"ok": True}
    finally:
        await client.close()


@app.get("/api/public/sub/{uuid_key}")
async def core_public_sub_data(uuid_key: str, request: Request):
    pw = request.query_params.get("p", request.query_params.get("pw", ""))
    async with SUBS_LOCK:
        group = next((dict(x) for x in SUBS.values() if x.get("uuid_key") == uuid_key), None)
    if not group: raise HTTPException(status_code=404, detail="اشتراک پیدا نشد")
    if group.get("password_hash") and not verify_password(pw, group["password_hash"]):
        return {"locked": True, "name": group.get("name")}
    client, inbound_id, inbound, clients = await _core_snapshot()
    try:
        wanted = set(str(x) for x in group.get("link_ids", []))
        rows = [x for x in clients if str(x.get("id")) in wanted]
        traffic = await _core_traffic_map(client, rows)
        links = []
        for row in rows:
            meta = LINKS.get(str(row.get("id")), {})
            url = subscription_url(str(row.get("subId") or ""))
            links.append({"label": meta.get("label") or row.get("email"), "active": bool(row.get("enable", False)),
                "sub_url": url, "vless_link": url, "subscription_url": url,
                "protocol": row.get("flow") or "VLESS", "used_bytes": int(traffic.get(str(row.get("id")), {}).get("used_bytes", 0) or 0),
                "traffic_known": bool(traffic.get(str(row.get("id")), {}).get("traffic_known")),
                "used_fmt": fmt_bytes(int(traffic.get(str(row.get("id")), {}).get("used_bytes", 0) or 0)) if traffic.get(str(row.get("id")), {}).get("traffic_known") else "نامشخص",
                "limit_bytes": int(row.get("totalGB", 0) or 0)})
        host = get_host(request)
        return {"locked": False, "name": group.get("name"), "desc": group.get("desc"), "links": links,
            "sub_url": f"https://{host}/sub-group/{uuid_key}",
            "total_used": sum(x["used_bytes"] for x in links if x.get("traffic_known")), "total_used_fmt": fmt_bytes(sum(x["used_bytes"] for x in links if x.get("traffic_known"))) if all(x.get("traffic_known") for x in links) else "نامشخص", "total_limit": sum(x["limit_bytes"] for x in links)}
    finally:
        await client.close()



# Core-backed operational telemetry. Never substitute local relay counters for
# the actual Xray/3x-ui online and traffic state.
@app.get("/stats")
async def core_get_stats(_=Depends(require_auth)):
    client, inbound_id, inbound, clients = await _core_snapshot()
    try:
        traffic = await _core_traffic_map(client, clients)
        known = all(x.get("traffic_known") for x in traffic.values())
        total_bytes = sum(int(x.get("used_bytes", 0) or 0) for x in traffic.values()) if known else None
        try:
            online = await client.online_clients()
        except XUIError as exc:
            raise HTTPException(status_code=502, detail="وضعیت اتصال‌های آنلاین از هسته دریافت نشد") from exc
        online_emails = set(online)
        active = sum(1 for row in clients if row.get("enable") and (not row.get("expiryTime") or int(row.get("expiryTime") or 0) > int(time.time() * 1000)))
        async with SUBS_LOCK:
            groups_count = len(SUBS)
        return {
            "uptime": uptime(),
            "total_bytes": total_bytes,
            "total_traffic_mb": round(total_bytes / (1024 * 1024), 2) if total_bytes is not None else None,
            "traffic_known": known,
            "total_requests": None,
            "total_errors": stats["total_errors"],
            "active_connections": sum(1 for row in clients if str(row.get("email") or "") in online_emails),
            "total_links": len(clients), "links_count": len(clients),
            "active_links": active, "subs_count": groups_count,
            "hourly": {}, "hourly_traffic": {},
            "recent_errors": list(error_logs)[-10:], "source": "core",
        }
    finally:
        await client.close()


@app.get("/api/connections")
async def core_get_connections(_=Depends(require_auth)):
    client, inbound_id, inbound, clients = await _core_snapshot()
    try:
        online = set(await client.online_clients())
        try:
            last_seen = await client.last_online()
        except XUIError:
            last_seen = {}
        rows = [row for row in clients if str(row.get("email") or "") in online]
        items = []
        for row in rows:
            email = str(row.get("email") or "")
            try:
                ips = await client.client_ips(email)
            except XUIError:
                ips = []
            stamp = int(last_seen.get(email, 0) or 0)
            if stamp:
                stamp = stamp / 1000 if stamp > 10**12 else stamp
                connected_at = datetime.fromtimestamp(stamp, IRAN_TZ).isoformat()
            else:
                connected_at = None
            items.append({
                "conn_id": email, "uuid": str(row.get("id") or ""),
                "label": str(LINKS.get(str(row.get("id") or ""), {}).get("label") or email),
                "ip": ips[-1] if ips else "نامشخص",
                "ips": ips, "transport": str(row.get("_pomp_protocol") or "unknown"),
                "connected_at": None, "last_seen_at": connected_at,
                "bytes": None, "bytes_fmt": "نامشخص",
                "source": "core",
            })
        return {"count": len(items), "connections": items, "source": "core"}
    finally:
        await client.close()


@app.get("/api/system")
async def core_system_info(_=Depends(require_auth)):
    client, inbound_id, inbound, clients = await _core_snapshot()
    try:
        traffic = await _core_traffic_map(client, clients)
        known = all(x.get("traffic_known") for x in traffic.values())
        total = sum(int(x.get("used_bytes", 0) or 0) for x in traffic.values()) if known else None
        online = set(await client.online_clients())
        try:
            import psutil
            cpu = psutil.cpu_percent()
            ram = psutil.virtual_memory().percent
        except Exception:
            cpu = None
            ram = None
        return {
            "app_name": APP_NAME, "app_version": APP_VERSION, "status": "stable",
            "team": "POMP NET MOHAMMAD", "manager": "POMP NET", "uptime": uptime(),
            "total_traffic": fmt_bytes(total) if total is not None else "نامشخص",
            "traffic_known": known, "total_requests": None,
            "active_connections": sum(1 for row in clients if str(row.get("email") or "") in online),
            "total_links": len(clients), "total_subs": len(SUBS),
            "cpu": cpu, "ram": ram, "source": "core",
        }
    finally:
        await client.close()



@app.get("/api/qr")
async def generate_local_qr(data: str, _=Depends(require_auth)):
    value = str(data or "").strip()
    if not value or len(value) > 4096:
        raise HTTPException(status_code=400, detail="محتوای QR نامعتبر است")
    try:
        import qrcode
        image = qrcode.make(value)
        output = io.BytesIO()
        image.save(output, format="PNG")
        return Response(output.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store, private"})
    except Exception as exc:
        logger.exception("Local QR generation failed")
        raise HTTPException(status_code=500, detail="ساخت QR محلی ناموفق بود") from exc

# ── Subscriptions ─────────────────────────────────────────────────────────────
@app.get("/sub/{uuid}")
@app.get("/sub/{uuid}/clash")
@app.get("/sub/{uuid}/singbox")
async def subscription_single(uuid: str, request: Request):
    async with LINKS_LOCK:
        link = LINKS.get(uuid)
    if not link or not is_link_allowed(link):
        raise HTTPException(status_code=404, detail="Config not found or inactive")

    host = get_host(request)
    fmt = request.query_params.get("format", "").lower()
    if request.url.path.endswith("/clash") or fmt == "clash":
        yaml_content = generate_clash_meta_yaml([(uuid, link)], host, config_display_name(link))
        return Response(content=yaml_content, media_type="text/yaml")
    elif request.url.path.endswith("/singbox") or fmt == "singbox":
        sb_json = generate_singbox_json([(uuid, link)], host)
        return Response(content=json.dumps(sb_json, indent=2), media_type="application/json")

    # Standard Base64
    vless_uri = vless_link_for_link(link, uuid, host)
    b64 = base64.b64encode(vless_uri.encode()).decode()

    used = link.get("used_bytes", 0)
    total = link.get("limit_bytes", 0)
    exp_ts = 0
    if link.get("expires_at"):
        try:
            exp_ts = int(datetime.fromisoformat(link["expires_at"]).timestamp())
        except Exception:
            exp_ts = 0

    headers = {
        "profile-title": quote(config_display_name(link)),
        "support-url": os.environ.get("SUPPORT_URL", ""),
        "profile-update-interval": "12",
        "Subscription-UserInfo": f"upload={used}; download=0; total={total}; expire={exp_ts}",
    }
    return Response(content=b64, media_type="text/plain", headers=headers)


@app.get("/sub-group/{uuid_key}")
@app.get("/sub-group/{uuid_key}/clash")
@app.get("/sub-group/{uuid_key}/singbox")
async def sub_group_subscription(uuid_key: str, request: Request):
    async with SUBS_LOCK:
        sub = next((s for s in SUBS.values() if s.get("uuid_key") == uuid_key), None)
    if not sub:
        raise HTTPException(status_code=404, detail="Group not found")

    if sub.get("password_hash"):
        pw = request.query_params.get("pw", "")
        if not verify_password(pw, sub["password_hash"]):
            raise HTTPException(status_code=403, detail="Password required or incorrect")

    host = get_host(request)
    link_ids = sub.get("link_ids", [])
    valid_links = []

    async with LINKS_LOCK:
        for lid in link_ids:
            lk = LINKS.get(lid)
            if lk and is_link_allowed(lk):
                valid_links.append((lid, lk))

    fmt = request.query_params.get("format", "").lower()
    if request.url.path.endswith("/clash") or fmt == "clash":
        yaml_content = generate_clash_meta_yaml(valid_links, host, sub.get("name", "POMP NET MOHAMMAD • GROUP"))
        return Response(content=yaml_content, media_type="text/yaml")
    elif request.url.path.endswith("/singbox") or fmt == "singbox":
        sb_json = generate_singbox_json(valid_links, host)
        return Response(content=json.dumps(sb_json, indent=2), media_type="application/json")

    # Standard Base64
    uris = [vless_link_for_link(lk, lid, host) for lid, lk in valid_links]
    content = base64.b64encode("\n".join(uris).encode()).decode()

    headers = {
        "profile-title": quote(sub.get("name", "POMP NET MOHAMMAD • GROUP")),
        "support-url": os.environ.get("SUPPORT_URL", ""),
        "profile-update-interval": "12",
    }
    return Response(content=content, media_type="text/plain", headers=headers)


@app.get("/sub-all")
async def subscription_all(request: Request, _=Depends(require_auth)):
    host = get_host(request)
    async with LINKS_LOCK:
        valid_links = [(uid, lk) for uid, lk in LINKS.items() if is_link_allowed(lk)]

    fmt = request.query_params.get("format", "").lower()
    if fmt == "clash":
        return Response(content=generate_clash_meta_yaml(valid_links, host, "POMP NET MOHAMMAD • ALL"), media_type="text/yaml")
    elif fmt == "singbox":
        return Response(content=json.dumps(generate_singbox_json(valid_links, host), indent=2), media_type="application/json")

    lines = [vless_link_for_link(lk, uid, host) for uid, lk in valid_links]
    return Response(content=base64.b64encode("\n".join(lines).encode()).decode(), media_type="text/plain")


# ── Captcha & Auth Endpoints ──────────────────────────────────────────────────
def _issue_captcha() -> tuple[str, str]:
    alphabet = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
    cid = secrets.token_urlsafe(16)
    code = "".join(secrets.choice(alphabet) for _ in range(5))
    LOGIN_CAPTCHAS[cid] = (code, time.time() + 300)
    now = time.time()
    for key in list(LOGIN_CAPTCHAS):
        if LOGIN_CAPTCHAS[key][1] < now:
            LOGIN_CAPTCHAS.pop(key, None)
    return cid, code


@app.get("/api/captcha")
async def get_captcha():
    cid, _ = _issue_captcha()
    return {"captcha_id": cid, "image_url": f"/api/captcha/{cid}/image"}


@app.get("/api/captcha/{captcha_id}/image")
async def captcha_image(captcha_id: str):
    challenge = LOGIN_CAPTCHAS.get(captcha_id)
    if not challenge or challenge[1] < time.time():
        raise HTTPException(status_code=404, detail="کد امنیتی منقضی شده است")
    try:
        from PIL import Image, ImageDraw, ImageFont
        image = Image.new("RGB", (180, 62), (15, 13, 23))
        draw = ImageDraw.Draw(image)
        for _ in range(18):
            x1, y1 = secrets.randbelow(180), secrets.randbelow(62)
            x2, y2 = secrets.randbelow(180), secrets.randbelow(62)
            draw.line((x1, y1, x2, y2), fill=(65, 48, 88), width=1)
        try:
            font = ImageFont.load_default(size=32)
        except TypeError:
            font = ImageFont.load_default()
        for index, char in enumerate(challenge[0]):
            draw.text((22 + index * 29, 19 + secrets.randbelow(7)), char,
                      font=font, fill=(245, 239, 255), stroke_width=1,
                      stroke_fill=(239, 35, 60))
        output = io.BytesIO()
        image.save(output, format="PNG", optimize=True)
        return Response(output.getvalue(), media_type="image/png",
                        headers={"Cache-Control": "no-store, no-cache, must-revalidate",
                                 "Pragma": "no-cache", "X-Content-Type-Options": "nosniff"})
    except Exception as exc:
        logger.exception("Captcha image rendering failed")
        raise HTTPException(status_code=500, detail="ساخت تصویر امنیتی ناموفق بود") from exc


@app.post("/api/login")
async def api_login(request: Request):
    body = await request.json()
    ip = client_ip(request)

    captcha_id = str(body.get("captcha_id", "")).strip()
    captcha_code = str(body.get("captcha_code", "")).strip().upper()
    challenge = LOGIN_CAPTCHAS.pop(captcha_id, None)

    if not challenge or challenge[1] < time.time() or not hmac.compare_digest(captcha_code, challenge[0]):
        raise HTTPException(status_code=401, detail="کد امنیتی اشتباه یا منقضی شده است / Invalid or expired captcha")

    if await login_rate_limited(ip):
        raise HTTPException(status_code=429, detail="تعداد تلاش‌های ناموفق بیش از حد مجاز است / Too many attempts")

    username = str(body.get("username", "")).strip()
    username_ok = hmac.compare_digest(username, AUTH["username"]) if username else False

    if not username_ok or not verify_password(str(body.get("password", "")), AUTH["password_hash"]):
        await record_login_failure(ip)
        log_activity("auth", f"تلاش ورود ناموفق از {ip}", "err")
        raise HTTPException(status_code=401, detail="نام کاربری یا رمز عبور اشتباه است / Invalid credentials")

    token = await create_session()
    log_activity("auth", f"ورود موفق مدیر به پنل از {ip}", "ok")
    resp = JSONResponse({"ok": True})
    resp.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=SESSION_TTL,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="lax",
        path="/",
    )
    return resp


@app.post("/api/logout")
async def api_logout(request: Request):
    await destroy_session(request.cookies.get(SESSION_COOKIE))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp


@app.get("/api/me")
async def api_me(request: Request):
    authenticated = await is_valid_session(request.cookies.get(SESSION_COOKIE))
    result = {"authenticated": authenticated, "app_name": APP_NAME, "version": APP_VERSION}
    if authenticated:
        result["username"] = AUTH["username"]
    return result


@app.post("/api/change-credentials")
async def change_credentials(request: Request, token=Depends(require_auth)):
    body = await request.json()
    if not verify_password(str(body.get("current_password", "")), AUTH["password_hash"]):
        raise HTTPException(status_code=400, detail="رمز عبور فعلی نادرست است")

    username = str(body.get("username", "")).strip()
    new_password = str(body.get("new_password", ""))

    if len(username) < 3 or len(username) > 64:
        raise HTTPException(status_code=400, detail="نام کاربری باید بین ۳ تا ۶۴ کاراکتر باشد")
    if new_password and len(new_password) < 6:
        raise HTTPException(status_code=400, detail="رمز جدید باید حداقل ۶ کاراکتر باشد")

    AUTH["username"] = username
    if new_password:
        AUTH["password_hash"] = hash_password(new_password)

    async with SESSIONS_LOCK:
        SESSIONS.clear()
        SESSIONS[token] = time.time() + SESSION_TTL

    await save_state()
    log_activity("auth", "مشخصات ورود مدیر با موفقیت تغییر یافت", "ok")
    return {"ok": True, "username": username}


# ── Telegram Settings Endpoints ───────────────────────────────────────────────
@app.get("/api/telegram/status")
async def telegram_status(_=Depends(require_auth)):
    try:
        from telegram_bot import get_bot_status
        return get_bot_status()
    except Exception:
        return {"configured": False, "running": False}


@app.post("/api/telegram/settings")
async def telegram_settings(request: Request, _=Depends(require_auth)):
    body = await request.json()
    token = str(body.get("token", "")).strip()
    admin_ids = str(body.get("admin_ids", "")).strip()
    token_file = DATA_DIR / "telegram_bot.token"
    token_tmp = token_file.with_suffix(".tmp")
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if token:
            with open(token_tmp, "w", encoding="utf-8") as handle:
                handle.write(token)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(token_tmp, 0o600)
            os.replace(token_tmp, token_file)
        else:
            token_file.unlink(missing_ok=True)
    except OSError as exc:
        token_tmp.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail="ذخیره امن توکن ربات ناموفق بود") from exc
    BOT_SETTINGS["token"] = token
    BOT_SETTINGS["admin_ids"] = admin_ids
    BOT_SETTINGS["enabled"] = bool(token)
    await save_state()

    try:
        from telegram_bot import configure_bot
        await configure_bot(token, admin_ids)
    except Exception as e:
        logger.warning(f"Could not configure Telegram bot: {e}")

    log_activity("telegram", "تنظیمات ربات تلگرام به‌روزرسانی شد", "ok")
    return {"ok": True}


# ── Stats, Activity, Connections ──────────────────────────────────────────────
@app.get("/stats")
async def get_stats(_=Depends(require_auth)):
    async with LINKS_LOCK:
        total_links = len(LINKS)
        active_links = sum(1 for l in LINKS.values() if l.get("active", True) and not is_link_expired(l))
        total_traffic = sum(l.get("used_bytes", 0) for l in LINKS.values())
    async with SUBS_LOCK:
        subs_count = len(SUBS)

    server_total_bytes = max(stats["total_bytes"], total_traffic)
    total_traffic_mb = round(server_total_bytes / (1024 * 1024), 2)

    return {
        "uptime": uptime(),
        "total_bytes": server_total_bytes,
        "total_traffic_mb": total_traffic_mb,
        "total_requests": stats["total_requests"],
        "total_errors": stats["total_errors"],
        "active_connections": len(connections),
        "total_links": total_links,
        "links_count": total_links,
        "active_links": active_links,
        "subs_count": subs_count,
        "hourly": dict(hourly_traffic),
        "hourly_traffic": dict(hourly_traffic),
        "recent_errors": list(error_logs)[-10:],
    }


@app.get("/api/activity")
async def get_activity(_=Depends(require_auth)):
    return {"logs": list(reversed(activity_logs))}


@app.get("/api/connections")
async def get_connections(_=Depends(require_auth)):
    items = []
    async with LINKS_LOCK:
        for cid, c in connections.items():
            link = LINKS.get(c.get("uuid", ""))
            bytes_val = c.get("bytes", 0)
            items.append({
                "conn_id": cid,
                "uuid": c.get("uuid"),
                "label": link.get("label", "Unknown") if link else "Unknown",
                "ip": c.get("ip", "127.0.0.1"),
                "transport": c.get("transport", "vless-ws"),
                "connected_at": c.get("connected_at", datetime.now().isoformat()),
                "bytes": bytes_val,
                "bytes_fmt": fmt_bytes(bytes_val),
            })
    return {
        "count": len(items),
        "connections": items,
    }


# ── Links Management Endpoints ────────────────────────────────────────────────
async def make_link(
    label: str,
    limit_value: float = 0,
    limit_unit: str = "GB",
    expires_days: float = 0,
    note: str = "",
    sub_id: str | None = None,
    protocol: str = DEFAULT_PROTOCOL,
    fingerprint: str | None = None,
    alpn: str | None = None,
    port: int | None = None,
    ip_limit: int = 0,
    speed_limit_value: float = 0,
    speed_limit_unit: str = "Mbps",
    clean_ip: str = "",
    limit_bytes: int | None = None,
    expires_at: str | None = None,
    speed_limit_bytes: int | None = None,
    plan: str = "vip",
) -> tuple[str, dict]:
    uid = generate_uuid()
    if limit_bytes is not None:
        final_limit_bytes = max(0, int(limit_bytes))
    else:
        final_limit_bytes = parse_size_to_bytes(limit_value, limit_unit) if limit_value > 0 else 0

    if expires_at is not None:
        final_expires_at = expires_at
    else:
        final_expires_at = (now_ir() + timedelta(days=expires_days)).isoformat() if expires_days > 0 else None

    if speed_limit_bytes is not None:
        final_speed_bytes = max(0, int(speed_limit_bytes))
    else:
        final_speed_bytes = parse_speed_to_bytes(speed_limit_value, speed_limit_unit) if speed_limit_value > 0 else 0

    proto = protocol if protocol in PROTOCOLS else DEFAULT_PROTOCOL
    fp = (fingerprint or DEFAULT_FINGERPRINT).strip()
    if fp not in FINGERPRINTS:
        fp = DEFAULT_FINGERPRINT

    link_data = {
        "label": label or "POMP NET MOHAMMAD • VIP",
        "plan": "premium" if str(plan).strip().lower() in {"premium", "پریمیوم", "gold"} else "vip",
        "active": True,
        "created_at": datetime.now().isoformat(),
        "used_bytes": 0,
        "limit_bytes": final_limit_bytes,
        "expires_at": final_expires_at,
        "note": note,
        "sub_id": sub_id,
        "protocol": proto,
        "fingerprint": fp,
        "alpn": (alpn or "").strip(),
        "port": port or DEFAULT_PORT,
        "ip_limit": max(0, int(ip_limit or 0)),
        "speed_limit_bytes": final_speed_bytes,
        "clean_ip": (clean_ip or "").strip(),
    }

    async with LINKS_LOCK:
        LINKS[uid] = link_data

    if sub_id:
        async with SUBS_LOCK:
            sub = SUBS.get(sub_id)
            if sub and uid not in sub.setdefault("link_ids", []):
                sub["link_ids"].append(uid)

    await save_state()
    log_activity("create", f"کانفیگ «{label}» ({proto}) ساخته شد", "ok")
    return uid, link_data


async def reset_link_usage_helper(uid: str):
    async with LINKS_LOCK:
        link = LINKS.get(uid)
        if not link:
            return None
        link["used_bytes"] = 0
    await save_state()
    log_activity("reset", f"مصرف کانفیگ «{link.get('label', uid[:8])}» صفر شد", "info")
    return link


async def renew_link_helper(uid: str, days: float = 30, reset_usage: bool = False):
    async with LINKS_LOCK:
        link = LINKS.get(uid)
        if not link:
            return None
        link["active"] = True
        cur_exp = link.get("expires_at")
        base_dt = now_ir()
        if cur_exp:
            try:
                dt = datetime.fromisoformat(cur_exp)
                if dt > base_dt:
                    base_dt = dt
            except Exception:
                pass
        link["expires_at"] = (base_dt + timedelta(days=days)).isoformat()
        if reset_usage:
            link["used_bytes"] = 0
    await save_state()
    log_activity("renew", f"کانفیگ «{link.get('label', uid[:8])}» برای {int(days)} روز تمدید شد", "ok")
    return link


def _configured_xui_inbound_id() -> int:
    raw = os.environ.get("XUI_INBOUND_ID", "").strip()
    try:
        inbound_id = int(raw)
    except (TypeError, ValueError):
        raise HTTPException(status_code=503, detail="3x-ui integration is not configured")
    if inbound_id <= 0:
        raise HTTPException(status_code=503, detail="3x-ui integration is not configured")
    return inbound_id


@app.get("/api/core/status")
async def core_status(_=Depends(require_auth)):
    if not adapter_configured():
        return JSONResponse(
            status_code=503,
            content={"connected": False, "core": "3x-ui", "detail": "integration_not_configured"},
        )
    client = XUIClient.from_env()
    try:
        inbounds = await client.list_inbounds()
        return {
            "connected": True,
            "core": "3x-ui",
            "inbound_count": len(inbounds),
            "inbounds": [
                {
                    "id": item.get("id"),
                    "remark": item.get("remark", ""),
                    "enable": bool(item.get("enable", False)),
                    "protocol": item.get("protocol", ""),
                    "port": item.get("port"),
                }
                for item in inbounds
            ],
        }
    except XUIError as exc:
        logger.warning("3x-ui connectivity check failed: %s", exc)
        raise HTTPException(status_code=502, detail="3x-ui API connection failed") from exc
    finally:
        await client.close()


@app.get("/api/core/clients")
async def core_clients(_=Depends(require_auth)):
    client, inbound_id, inbound, rows = await _core_snapshot()
    try:
        return {
            "inbound_id": inbound_id,
            "clients": [
                {
                    "id": item.get("id"),
                    "email": item.get("email"),
                    "enable": bool(item.get("enable", False)),
                    "expiryTime": item.get("expiryTime", 0),
                    "totalGB": item.get("totalGB", 0),
                    "limitIp": item.get("limitIp", 0),
                    "subId": item.get("subId", ""),
                    "inbound_ids": _core_target_inbound_ids(item, inbound_id),
                    "protocol": item.get("_pomp_protocol", "unknown"),
                    "subscription_url": subscription_url(str(item.get("subId") or "")),
                }
                for item in rows
            ],
        }
    except XUIError as exc:
        logger.warning("3x-ui client listing failed: %s", exc)
        raise HTTPException(status_code=502, detail="3x-ui API request failed") from exc
    finally:
        await client.close()


@app.post("/api/core/clients")
async def core_create_client(request: Request, _=Depends(require_auth)):
    if not adapter_configured():
        raise HTTPException(status_code=503, detail="3x-ui integration is not configured")
    body = await request.json()
    inbound_id = _configured_xui_inbound_id()
    label = str(body.get("label") or "POMP NET Client").strip()[:64]
    if not label:
        raise HTTPException(status_code=422, detail="Client label is required")
    uid = generate_uuid()
    email = f"pomp-{uid[:8]}"
    total_gb = max(0, int(body.get("total_gb", 0) or 0))
    expiry_days = max(0, int(body.get("expiry_days", 0) or 0))
    expiry_ms = int((time.time() + expiry_days * 86400) * 1000) if expiry_days else 0
    client = XUIClient.from_env()
    try:
        sub_id = secrets.token_urlsafe(9)
        sub_url = subscription_url(sub_id)
        if not sub_url:
            raise HTTPException(
                status_code=503,
                detail="XUI_SUB_URL_TEMPLATE must be configured before creating clients",
            )
        await client.add_client(
            inbound_id,
            client_uuid=uid,
            email=email,
            total_gb=total_gb,
            expiry_time_ms=expiry_ms,
            limit_ip=max(0, int(body.get("limit_ip", 0) or 0)),
            flow=str(body.get("flow") or ""),
            sub_id=sub_id,
        )
        log_activity("create", f"3x-ui client «{label}» created", "ok")
        return {"ok": True, "core": "3x-ui", "inbound_id": inbound_id, "uuid": uid, "email": email, "sub_id": sub_id, "subscription_url": sub_url}
    except (XUIError, ValueError) as exc:
        logger.warning("3x-ui client creation failed: %s", exc)
        raise HTTPException(status_code=502, detail="3x-ui did not confirm client creation") from exc
    finally:
        await client.close()


@app.patch("/api/core/clients/{client_uuid}")
async def core_update_client(client_uuid: str, request: Request, _=Depends(require_auth)):
    body = await request.json()
    client, inbound_id, inbound, clients = await _core_snapshot()
    try:
        current = next((dict(item) for item in clients if str(item.get("id")) == client_uuid), None)
        if current is None:
            raise HTTPException(status_code=404, detail="Core client was not found")
        if "enable" in body:
            current["enable"] = bool(body["enable"])
        if "total_gb" in body:
            current["totalGB"] = max(0, int(body["total_gb"] or 0)) * 1024**3
        if "expiry_time_ms" in body:
            current["expiryTime"] = max(0, int(body["expiry_time_ms"] or 0))
        if "limit_ip" in body:
            current["limitIp"] = max(0, int(body["limit_ip"] or 0))
        if "flow" in body:
            current["flow"] = str(body["flow"] or "")
        target_ids = _core_target_inbound_ids(current, inbound_id)
        await asyncio.gather(*(client.update_client(target_id, _core_native_client(current)) for target_id in target_ids))
        log_activity("update", f"Core client {client_uuid[:8]} updated", "ok")
        return {
            "ok": True, "core": "3x-ui", "inbound_ids": target_ids,
            "client": {
                "id": current.get("id"), "email": current.get("email"),
                "enable": current.get("enable", True), "totalGB": current.get("totalGB", 0),
                "expiryTime": current.get("expiryTime", 0), "limitIp": current.get("limitIp", 0),
            },
        }
    except (XUIError, ValueError) as exc:
        logger.warning("3x-ui client update failed: %s", exc)
        raise HTTPException(status_code=502, detail="Core did not confirm client update") from exc
    finally:
        await client.close()


@app.get("/api/core/clients/{client_uuid}/traffic")
async def core_client_traffic(client_uuid: str, _=Depends(require_auth)):
    client, inbound_id, inbound, clients = await _core_snapshot()
    try:
        target = next((item for item in clients if str(item.get("id")) == client_uuid), None)
        if target is None:
            raise HTTPException(status_code=404, detail="Core client was not found")
        traffic = await client.client_traffic(str(target.get("email") or ""))
        return {"core": "3x-ui", "client_uuid": client_uuid, "inbound_ids": _core_target_inbound_ids(target, inbound_id), "traffic": traffic}
    except (XUIError, ValueError) as exc:
        logger.warning("3x-ui client traffic lookup failed: %s", exc)
        raise HTTPException(status_code=502, detail="Core traffic lookup failed") from exc
    finally:
        await client.close()


@app.post("/api/core/clients/{client_uuid}/reset-traffic")
async def core_reset_client_traffic(client_uuid: str, _=Depends(require_auth)):
    client, inbound_id, inbound, clients = await _core_snapshot()
    try:
        target = next((item for item in clients if str(item.get("id")) == client_uuid), None)
        if target is None:
            raise HTTPException(status_code=404, detail="Core client was not found")
        target_ids = _core_target_inbound_ids(target, inbound_id)
        await asyncio.gather(*(client.reset_client_traffic(target_id, str(target.get("email") or "")) for target_id in target_ids))
        log_activity("reset", f"Core client {client_uuid[:8]} traffic reset", "ok")
        return {"ok": True, "core": "3x-ui", "inbound_ids": target_ids, "client_uuid": client_uuid}
    except (XUIError, ValueError) as exc:
        logger.warning("3x-ui client traffic reset failed: %s", exc)
        raise HTTPException(status_code=502, detail="Core did not confirm traffic reset") from exc
    finally:
        await client.close()


@app.delete("/api/core/clients/{client_uuid}")
async def core_delete_client(client_uuid: str, _=Depends(require_auth)):
    client, inbound_id, inbound, clients = await _core_snapshot()
    try:
        target = next((item for item in clients if str(item.get("id")) == client_uuid), None)
        if target is None:
            raise HTTPException(status_code=404, detail="Core client was not found")
        target_ids = _core_target_inbound_ids(target, inbound_id)
        await asyncio.gather(*(client.delete_client(target_id, client_uuid) for target_id in target_ids))
        return {"ok": True, "core": "3x-ui", "inbound_ids": target_ids, "client_uuid": client_uuid}
    except XUIError as exc:
        logger.warning("3x-ui client deletion failed: %s", exc)
        raise HTTPException(status_code=502, detail="Core did not confirm client deletion") from exc
    finally:
        await client.close()


@app.get("/api/links")
async def list_links(request: Request, _=Depends(require_auth)):
    host = get_host(request)
    result = []
    async with LINKS_LOCK:
        for uid, lk in LINKS.items():
            item = dict(lk)
            item["uuid"] = uid
            item["expired"] = is_link_expired(lk)
            item["connected_ips"] = len(unique_ips_for_uuid(uid))
            item["vless_link"] = vless_link_for_link(lk, uid, host)
            item["sub_url"] = f"https://{host}/sub/{uid}"
            item["clash_url"] = f"https://{host}/sub/{uid}/clash"
            item["singbox_url"] = f"https://{host}/sub/{uid}/singbox"
            result.append(item)
    return {"links": result}


@app.patch("/api/links/{uid}")
async def update_link(uid: str, request: Request, _=Depends(require_auth)):
    body = await request.json()
    async with LINKS_LOCK:
        link = LINKS.get(uid)
        if not link:
            raise HTTPException(status_code=404, detail="کانفیگ یافت نشد")

        if "label" in body:
            link["label"] = str(body["label"]).strip()
        if "active" in body:
            link["active"] = bool(body["active"])
        if "note" in body:
            link["note"] = str(body["note"]).strip()
        if "clean_ip" in body:
            link["clean_ip"] = str(body["clean_ip"]).strip()
        if "reset_usage" in body and body["reset_usage"]:
            link["used_bytes"] = 0
        if "limit_value" in body:
            val = float(body["limit_value"] or 0)
            unit = body.get("limit_unit", "GB")
            link["limit_bytes"] = parse_size_to_bytes(val, unit) if val > 0 else 0
        if "expires_days" in body:
            days = float(body["expires_days"] or 0)
            link["expires_at"] = (now_ir() + timedelta(days=days)).isoformat() if days > 0 else None
        if "protocol" in body:
            proto = body["protocol"]
            if proto in PROTOCOLS:
                link["protocol"] = proto
        if "fingerprint" in body:
            fp = str(body["fingerprint"]).strip()
            if fp in FINGERPRINTS:
                link["fingerprint"] = fp
        if "alpn" in body:
            link["alpn"] = str(body["alpn"]).strip()
        if "port" in body:
            link["port"] = int(body["port"] or DEFAULT_PORT)
        if "ip_limit" in body:
            link["ip_limit"] = max(0, int(body["ip_limit"] or 0))
        if "speed_limit_value" in body:
            sval = float(body["speed_limit_value"] or 0)
            sunit = body.get("speed_limit_unit", "Mbps")
            link["speed_limit_bytes"] = parse_speed_to_bytes(sval, sunit) if sval > 0 else 0
            from speed_limit import reset_bucket
            reset_bucket(uid)

    await save_state()
    log_activity("update", f"کانفیگ «{link.get('label', uid[:8])}» ویرایش شد", "info")
    return {"ok": True, "link": link}


@app.post("/api/links/{uid}/renew")
async def renew_link(uid: str, request: Request, _=Depends(require_auth)):
    body = await request.json() if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() == "application/json" else {}
    add_days = float(body.get("days", 30) or 30)
    reset_usage = bool(body.get("reset_usage", True))
    link = await renew_link_helper(uid, days=add_days, reset_usage=reset_usage)
    if not link:
        raise HTTPException(status_code=404, detail="کانفیگ یافت نشد")
    return {"ok": True, "expires_at": link["expires_at"], "used_bytes": link["used_bytes"]}


@app.post("/api/links/{uid}/reset")
async def reset_link_usage(uid: str, _=Depends(require_auth)):
    link = await reset_link_usage_helper(uid)
    if not link:
        raise HTTPException(status_code=404, detail="کانفیگ یافت نشد")
    return {"ok": True}


@app.delete("/api/links/{uid}")
async def delete_link(uid: str, _=Depends(require_auth)):
    label = await remove_link(uid)
    if not label:
        raise HTTPException(status_code=404, detail="کانفیگ یافت نشد")
    return {"ok": True}


@app.get("/api/links/export")
async def export_links(request: Request, _=Depends(require_auth)):
    host = get_host(request)
    links_out = []
    async with LINKS_LOCK:
        for uid, lk in LINKS.items():
            if lk.get("active", True) and not is_link_expired(lk):
                links_out.append(vless_link_for_link(lk, uid, host))
    return {"count": len(links_out), "links": links_out}


# ── Sub-Groups Endpoints ──────────────────────────────────────────────────────
@app.post("/api/subs")
async def create_sub(request: Request, _=Depends(require_auth)):
    body = await request.json()
    name = (body.get("name") or "گروه جدید POMP NET").strip()[:60]
    desc = (body.get("desc") or "").strip()[:200]
    password = (body.get("password") or "").strip()
    sub_id, sub = await create_sub_group(name=name, desc=desc, password=password)
    return {"ok": True, "sub_id": sub_id, "uuid_key": sub["uuid_key"]}


@app.get("/api/subs")
async def list_subs(request: Request, _=Depends(require_auth)):
    host = get_host(request)
    result = []
    async with SUBS_LOCK:
        for sid, sub in SUBS.items():
            item = dict(sub)
            item["sub_id"] = sid
            item["has_password"] = bool(sub.get("password_hash"))
            item["public_url"] = f"https://{host}/p/{sub.get('uuid_key')}"
            item["sub_url"] = f"https://{host}/sub-group/{sub.get('uuid_key')}"
            item["clash_url"] = f"https://{host}/sub-group/{sub.get('uuid_key')}/clash"
            item["singbox_url"] = f"https://{host}/sub-group/{sub.get('uuid_key')}/singbox"
            link_ids = list(sub.get("link_ids", []))
            async with LINKS_LOCK:
                group_links = [LINKS[lid] for lid in link_ids if lid in LINKS]
            item["links_count"] = len(group_links)
            item["active_count"] = sum(1 for lk in group_links if is_link_allowed(lk))
            item["total_used_fmt"] = fmt_bytes(sum(int(lk.get("used_bytes", 0) or 0) for lk in group_links))
            item.pop("password_hash", None)
            result.append(item)
    return {"subs": result}


@app.patch("/api/subs/{sub_id}")
async def patch_sub(sub_id: str, request: Request, _=Depends(require_auth)):
    body = await request.json()
    async with SUBS_LOCK:
        sub = SUBS.get(sub_id)
        if not sub:
            raise HTTPException(status_code=404, detail="گروه ساب یافت نشد")
        if "name" in body:
            sub["name"] = str(body["name"]).strip()[:60]
        if "desc" in body:
            sub["desc"] = str(body["desc"]).strip()[:200]
        if "link_ids" in body and isinstance(body["link_ids"], list):
            requested = list(dict.fromkeys(str(x) for x in body["link_ids"]))
            async with LINKS_LOCK:
                missing = [x for x in requested if x not in LINKS]
                if missing:
                    raise HTTPException(status_code=400, detail="یک یا چند کانفیگ یافت نشد")
                old_ids = set(sub.get("link_ids", []))
                new_ids = set(requested)
                for lid in old_ids - new_ids:
                    if lid in LINKS and LINKS[lid].get("sub_id") == sub_id:
                        LINKS[lid]["sub_id"] = None
                for lid in new_ids:
                    if LINKS[lid].get("sub_id") and LINKS[lid].get("sub_id") != sub_id:
                        old_sid = LINKS[lid]["sub_id"]
                        if old_sid in SUBS:
                            SUBS[old_sid]["link_ids"] = [x for x in SUBS[old_sid].get("link_ids", []) if x != lid]
                    LINKS[lid]["sub_id"] = sub_id
            sub["link_ids"] = requested
    await save_state()
    log_activity("sub", f"گروه اشتراک «{sub.get('name')}» ویرایش شد", "ok")
    safe_sub = dict(sub)
    safe_sub.pop("password_hash", None)
    return {"ok": True, "sub": safe_sub}


@app.delete("/api/subs/{sub_id}")
async def delete_sub(sub_id: str, _=Depends(require_auth)):
    ok = await remove_sub_group(sub_id)
    if not ok:
        raise HTTPException(status_code=404, detail="گروه یافت نشد")
    return {"ok": True}


@app.post("/api/subs/{sub_id}/links")
async def assign_link_to_sub(sub_id: str, request: Request, _=Depends(require_auth)):
    body = await request.json()
    link_id = body.get("link_id")
    action = body.get("action", "add")

    async with SUBS_LOCK:
        sub = SUBS.get(sub_id)
        if not sub:
            raise HTTPException(status_code=404, detail="گروه یافت نشد")
        if not isinstance(link_id, str):
            raise HTTPException(status_code=400, detail="شناسه کانفیگ نامعتبر است")
        async with LINKS_LOCK:
            if link_id not in LINKS:
                raise HTTPException(status_code=404, detail="کانفیگ یافت نشد")
        lids = sub.setdefault("link_ids", [])
        if action == "add" and link_id not in lids:
            lids.append(link_id)
        elif action == "remove" and link_id in lids:
            lids.remove(link_id)

    await save_state()
    return {"ok": True}


# ── Subscriber Public Page (/p/{uuid_key}) ────────────────────────────────────
@app.get("/p/{uuid_key}", response_class=HTMLResponse)
async def public_sub_page(uuid_key: str, request: Request):
    from pages import get_public_page_html
    return HTMLResponse(content=get_public_page_html(uuid_key))


@app.get("/api/public/sub/{uuid_key}")
async def public_sub_data(uuid_key: str, request: Request):
    pw = request.query_params.get("p", request.query_params.get("pw", ""))
    async with SUBS_LOCK:
        sub = next((s for s in SUBS.values() if s.get("uuid_key") == uuid_key), None)
    if not sub:
        raise HTTPException(status_code=404, detail="اشتراک یافت نشد")

    if sub.get("password_hash"):
        if not pw or not verify_password(pw, sub["password_hash"]):
            return {"locked": True, "name": sub.get("name")}

    host = get_host(request)
    links_out = []
    tot_used = 0
    tot_limit = 0

    async with LINKS_LOCK:
        for lid in sub.get("link_ids", []):
            lk = LINKS.get(lid)
            if not lk:
                continue
            tot_used += lk.get("used_bytes", 0)
            tot_limit += lk.get("limit_bytes", 0)
            used = int(lk.get("used_bytes", 0) or 0)
            limit = int(lk.get("limit_bytes", 0) or 0)
            links_out.append({
                "label": lk.get("label"),
                "protocol": lk.get("protocol"),
                "vless_link": vless_link_for_link(lk, lid, host),
                "sub_url": f"https://{host}/sub/{lid}",
                "active": lk.get("active", True),
                "expired": is_link_expired(lk),
                "used_bytes": used,
                "limit_bytes": limit,
                "used_fmt": fmt_bytes(used),
                "connections": sum(1 for c in connections.values() if c.get("uuid") == lid),
            })

    return {
        "locked": False,
        "name": sub.get("name"),
        "desc": sub.get("desc"),
        "links": links_out,
        "total_used": tot_used,
        "total_limit": tot_limit,
        "total_used_fmt": fmt_bytes(tot_used),
        "active_connections": sum(1 for c in connections.values() if c.get("uuid") in set(sub.get("link_ids", []))),
        "sub_url": f"https://{host}/sub-group/{uuid_key}",
        "clash_url": f"https://{host}/sub-group/{uuid_key}/clash",
        "singbox_url": f"https://{host}/sub-group/{uuid_key}/singbox",
    }


# ── HTML Views ────────────────────────────────────────────────────────────────
@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    if await is_valid_session(request.cookies.get(SESSION_COOKIE)):
        return RedirectResponse(url="/dashboard")

    from pages import LOGIN_HTML
    cid, _ = _issue_captcha()
    html = LOGIN_HTML.replace("__CAPTCHA_ID__", cid).replace(
        "__CAPTCHA_IMAGE__", f"/api/captcha/{cid}/image"
    )
    return HTMLResponse(content=html, headers={"Cache-Control": "no-store"})


@app.get("/dashboard", response_class=HTMLResponse)
async def dashboard(request: Request):
    if not await is_valid_session(request.cookies.get(SESSION_COOKIE)):
        return RedirectResponse(url="/login")
    from pages import DASHBOARD_HTML
    return HTMLResponse(content=DASHBOARD_HTML)


# ── WebSocket & XHTTP Route Mounting ──────────────────────────────────────────
from relay_vless import websocket_tunnel
app.add_api_websocket_route("/ws/{uuid}", websocket_tunnel)
app.add_api_websocket_route("/trojan/{uuid}", websocket_tunnel)

from xhttp_siz10 import router as xhttp_router
app.include_router(xhttp_router)
