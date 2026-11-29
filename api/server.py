"""
DriveDesk - a single-user Google Drive file manager.

Environment variables (set these in Vercel Project Settings -> Environment Variables):
  APP_USERNAME               optional, defaults to "zacode123zahid"
  APP_PASSWORD_HASH          required, scrypt hash produced by the command below
  SESSION_SECRET             required, 32+ random bytes (base64/hex/plain)
  GOOGLE_CLIENT_ID           required, OAuth 2.0 web client id
  GOOGLE_CLIENT_SECRET       required, OAuth 2.0 web client secret
  GOOGLE_REFRESH_TOKEN       required, refresh token for scope drive.file
  GOOGLE_DRIVE_ROOT_FOLDER_ID optional, id of an app-created/authorized folder
  GOOGLE_DRIVE_ROOT_FOLDER_NAME optional, defaults to "DriveDesk" (auto-created)
  COOKIE_SECURE              optional, "true" by default; set "false" only for local HTTP
  APP_ORIGIN                 optional, e.g. https://your-project.vercel.app
  MAX_UPLOAD_BYTES           optional, defaults to 5 GiB

Generate the password hash locally (never send the password to the server):
  python -c "import hashlib,secrets,base64; p=b'REPLACE_ME'; s=secrets.token_bytes(16); h=hashlib.scrypt(p,salt=s,n=16384,r=8,p=1,dklen=32); print('scrypt$16384$8$1$'+base64.b64encode(s).decode()+'$'+base64.b64encode(h).decode())"

Generate SESSION_SECRET locally:
  python -c "import secrets; print(secrets.token_urlsafe(48))"

Getting GOOGLE_REFRESH_TOKEN:
  1. In Google Cloud Console, enable the Google Drive API and configure the OAuth consent screen.
  2. Create an OAuth client ID of type "Web application" and add
     https://developers.google.com/oauthplayground as an authorized redirect URI.
  3. Open https://developers.google.com/oauthplayground, open the gear menu, tick
     "Use your own OAuth credentials", enter the client id/secret, authorize
     https://www.googleapis.com/auth/drive.file, exchange the authorization code,
     and copy the refresh_token value.
  4. Optionally set GOOGLE_DRIVE_ROOT_FOLDER_ID to an existing folder id created by
     this app. If omitted, DriveDesk creates or finds GOOGLE_DRIVE_ROOT_FOLDER_NAME
     directly under My Drive.

Security notes:
  * The browser never receives Google credentials. All Drive calls happen server-side.
  * Google OAuth scope is drive.file (least privilege). Google does not offer a
    folder-scoped OAuth scope; DriveDesk additionally enforces the configured root
    folder on every operation. Files created outside this app are not visible to
    drive.file, so the root folder should be created/authorized by DriveDesk.
  * Sessions are signed HttpOnly cookies. Mutations require a double-submit CSRF
    token and a same-origin check. Login attempts are rate limited in memory.
  * Because the deliverable is exactly two files, this module includes a small
    stdlib ASGI fallback. FastAPI is used when installed; on a zero-config Vercel
    Python deployment without a requirements file, the same routes still run.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import logging
import math
import mimetypes
import os
import re
import secrets
import shutil
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from http.cookies import SimpleCookie
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator, Iterator

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("drivedesk")


# ---------------------------------------------------------------------------
# Errors and optional FastAPI
# ---------------------------------------------------------------------------

class AppError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers or {}


try:
    from fastapi import FastAPI, Request  # type: ignore
    from fastapi.responses import JSONResponse, Response, StreamingResponse  # type: ignore

    FASTAPI_AVAILABLE = True
except Exception:  # pragma: no cover - exercised on a bare Vercel Python runtime
    FastAPI = None  # type: ignore
    Request = Any  # type: ignore
    FASTAPI_AVAILABLE = False


# ---------------------------------------------------------------------------
# Minimal ASGI fallback (only used when FastAPI is unavailable)
# ---------------------------------------------------------------------------

_SENTINEL = object()


class MiniHeaders:
    def __init__(self, pairs: list[tuple[str, str]]):
        def text(value: Any) -> str:
            if isinstance(value, bytes):
                return value.decode("latin-1")
            return str(value)
        self._data = {text(k).lower(): text(v) for k, v in pairs}

    def get(self, key: str, default: str | None = None) -> str | None:
        return self._data.get(key.lower(), default)

    def __getitem__(self, key: str) -> str:
        return self._data[key.lower()]

    def __contains__(self, key: str) -> bool:
        return key.lower() in self._data

    def items(self):
        return self._data.items()


class MiniRequest:
    def __init__(self, scope: dict[str, Any], body: bytes, path_params: dict[str, str]):
        self.scope = scope
        self._body = body
        self.path_params = path_params
        self.method = scope.get("method", "GET").upper()
        self.headers = MiniHeaders(scope.get("headers", []))
        self.query_params = dict(urllib.parse.parse_qsl(scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True))
        self.cookies: dict[str, str] = {}
        raw_cookie = self.headers.get("cookie")
        if raw_cookie:
            try:
                jar = SimpleCookie()
                jar.load(raw_cookie)
                self.cookies = {k: morsel.value for k, morsel in jar.items()}
            except Exception:
                self.cookies = {}
        client = scope.get("client")
        host = client[0] if client else ""
        self.client = SimpleNamespace(host=host)

    async def body(self) -> bytes:
        return self._body


class MiniResponse:
    def __init__(
        self,
        content: bytes | str = b"",
        status_code: int = 200,
        media_type: str | None = None,
        headers: dict[str, str] | list[tuple[str, str]] | None = None,
    ):
        self.status_code = int(status_code)
        self.body: Any = content.encode("utf-8") if isinstance(content, str) else content
        if headers is None:
            self.headers: list[tuple[str, str]] = []
        elif isinstance(headers, dict):
            self.headers = list(headers.items())
        else:
            self.headers = list(headers)
        if media_type and not any(k.lower() == "content-type" for k, _ in self.headers):
            self.headers.append(("content-type", media_type))

    def set_cookie(
        self,
        key: str,
        value: str,
        max_age: int | None = None,
        path: str = "/",
        secure: bool = True,
        httponly: bool = True,
        samesite: str = "strict",
    ) -> None:
        parts = [f"{key}={value}", f"Path={path}", f"SameSite={samesite.capitalize()}"]
        if httponly:
            parts.append("HttpOnly")
        if secure:
            parts.append("Secure")
        if max_age is not None:
            parts.append(f"Max-Age={int(max_age)}")
        self.headers.append(("set-cookie", "; ".join(parts)))

    def delete_cookie(self, key: str, path: str = "/", secure: bool = True, httponly: bool = True) -> None:
        self.set_cookie(key, "", max_age=0, path=path, secure=secure, httponly=httponly)

    async def send(self, send) -> None:
        raw = [(str(k).lower().encode("latin-1"), str(v).encode("latin-1")) for k, v in self.headers]
        await send({"type": "http.response.start", "status": self.status_code, "headers": raw})
        await send({"type": "http.response.body", "body": self.body or b"", "more_body": False})


class MiniStreamingResponse(MiniResponse):
    async def send(self, send) -> None:
        raw = [(str(k).lower().encode("latin-1"), str(v).encode("latin-1")) for k, v in self.headers]
        await send({"type": "http.response.start", "status": self.status_code, "headers": raw})
        iterator = self.body
        try:
            if hasattr(iterator, "__aiter__"):
                async for chunk in iterator:
                    if chunk:
                        await send({"type": "http.response.body", "body": bytes(chunk), "more_body": True})
            else:
                it = iter(iterator)
                while True:
                    chunk = await asyncio.to_thread(next, it, _SENTINEL)
                    if chunk is _SENTINEL:
                        break
                    if chunk:
                        await send({"type": "http.response.body", "body": bytes(chunk), "more_body": True})
        except Exception:
            log.exception("streaming response failed")
        finally:
            close = getattr(iterator, "close", None)
            if close:
                try:
                    close()
                except Exception:
                    pass
        await send({"type": "http.response.body", "body": b"", "more_body": False})


class MiniJSONResponse(MiniResponse):
    def __init__(self, data: Any, status_code: int = 200, headers: dict[str, str] | None = None):
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        super().__init__(body, status_code=status_code, media_type="application/json; charset=utf-8", headers=headers)


class MiniApp:
    def __init__(self):
        self.routes: list[tuple[str, re.Pattern[str], Any]] = []

    def add_route(self, method: str, path: str, handler: Any) -> None:
        parts = path.strip("/").split("/") if path.strip("/") else []
        pattern_parts: list[str] = []
        for part in parts:
            match = re.fullmatch(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", part)
            if match:
                pattern_parts.append(f"(?P<{match.group(1)}>[^/]+)")
            else:
                pattern_parts.append(re.escape(part))
        pattern = "^/" + "/".join(pattern_parts) + "/?$" if pattern_parts else "^/$"
        self.routes.append((method.upper(), re.compile(pattern), handler))

    def route(self, method: str, path: str):
        def decorator(handler: Any):
            self.add_route(method, path, handler)
            return handler
        return decorator

    def get(self, path: str):
        return self.route("GET", path)

    def post(self, path: str):
        return self.route("POST", path)

    def patch(self, path: str):
        return self.route("PATCH", path)

    def put(self, path: str):
        return self.route("PUT", path)

    def delete(self, path: str):
        return self.route("DELETE", path)

    def options(self, path: str):
        return self.route("OPTIONS", path)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
            return
        if scope.get("type") != "http":
            return
        path = scope.get("path", "/")
        method = scope.get("method", "GET").upper()
        for route_method, pattern, handler in self.routes:
            if route_method != method and not (route_method == "GET" and method == "HEAD"):
                continue
            match = pattern.match(path)
            if not match:
                continue
            try:
                body = await _read_asgi_body(receive)
                request = MiniRequest(scope, body, match.groupdict())
                response = await handler(request)
                if response is None:
                    response = MiniJSONResponse({"ok": True})
            except AppError as exc:
                response = MiniJSONResponse({"error": {"code": exc.code, "message": exc.message}}, status_code=exc.status, headers=exc.headers)
            except Exception:
                log.exception("unhandled request error")
                response = MiniJSONResponse({"error": {"code": "internal_error", "message": "The server could not complete that request."}}, status_code=500)
            add_security_headers(response, path)
            await response.send(send)
            return
        response = MiniJSONResponse({"error": {"code": "not_found", "message": "Not found."}}, status_code=404)
        add_security_headers(response, path)
        await response.send(send)


async def _read_asgi_body(receive: Any) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        message = await receive()
        if message["type"] != "http.request":
            continue
        chunk = message.get("body", b"")
        total += len(chunk)
        if total > 6 * 1024 * 1024:
            raise AppError(413, "body_too_large", "Request body is too large.")
        chunks.append(chunk)
        if not message.get("more_body", False):
            break
    return b"".join(chunks)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "no", "off", ""}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default


APP_USERNAME = (os.environ.get("APP_USERNAME") or "zacode123zahid").strip()
APP_PASSWORD_HASH = (os.environ.get("APP_PASSWORD_HASH") or "").strip()
SESSION_SECRET = (os.environ.get("SESSION_SECRET") or "").encode("utf-8")
COOKIE_SECURE = _env_bool("COOKIE_SECURE", True)
APP_ORIGIN = (os.environ.get("APP_ORIGIN") or "").rstrip("/")
GOOGLE_CLIENT_ID = (os.environ.get("GOOGLE_CLIENT_ID") or "").strip()
GOOGLE_CLIENT_SECRET = (os.environ.get("GOOGLE_CLIENT_SECRET") or "").strip()
GOOGLE_REFRESH_TOKEN = (os.environ.get("GOOGLE_REFRESH_TOKEN") or "").strip()
GOOGLE_DRIVE_ROOT_FOLDER_ID = (os.environ.get("GOOGLE_DRIVE_ROOT_FOLDER_ID") or "").strip()
GOOGLE_DRIVE_ROOT_FOLDER_NAME = (os.environ.get("GOOGLE_DRIVE_ROOT_FOLDER_NAME") or "DriveDesk").strip()
GITHUB_USERNAME = (os.environ.get("GITHUB_USERNAME") or "zacode123").strip()
GITHUB_TOKEN = (os.environ.get("GITHUB_TOKEN") or "").strip()
GITHUB_API = "https://api.github.com"
GITHUB_CACHE_TTL = 3 * 24 * 60 * 60
GITHUB_TIMEOUT = 8.0
GITHUB_ALLOWED_ORIGINS = ("https://zacode123.vercel.app", "https://zahidarman.vercel.app")
MAX_UPLOAD_BYTES = max(1, _env_int("MAX_UPLOAD_BYTES", 5 * 1024 * 1024 * 1024))
CHUNK_SIZE = 2 * 1024 * 1024
SESSION_TTL = 8 * 60 * 60
UPLOAD_TTL = 60 * 60
LOGIN_LOCK_BASE = 5 * 60
LOGIN_LOCK_STEP = 3
LOGIN_LOCK_MAX = 24 * 60 * 60
LOGIN_STATE_TTL = 24 * 60 * 60
TELEMETRY_TTL = 60
TELEMETRY_MAX_ITEMS = 5000
TELEMETRY_MAX_FOLDERS = 1000
TELEMETRY_TIME_BUDGET = 20.0

SESSION_COOKIE = "dd_session"
CSRF_COOKIE = "dd_csrf"
UPLOAD_COOKIE_PREFIX = "dd_up_"

DRIVE_API = "https://www.googleapis.com/drive/v3"
UPLOAD_API = "https://www.googleapis.com/upload/drive/v3"
TOKEN_URL = "https://oauth2.googleapis.com/token"
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
FOLDER_MIME = "application/vnd.google-apps.folder"
SHORTCUT_MIME = "application/vnd.google-apps.shortcut"
GOOGLE_APPS_PREFIX = "application/vnd.google-apps."
IMAGE_MIMES = {
    "image/jpeg", "image/png", "image/gif", "image/webp", "image/avif",
    "image/bmp", "image/x-icon", "image/heic", "image/heif",
}
FILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,220}$")
UPLOAD_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
MIME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+\-]{0,126}/[A-Za-z0-9][A-Za-z0-9!#$&^_.+\-]{0,126}$")

INDEX_PATH = Path(__file__).resolve().with_name("index.html")


def _parse_password_hash(value: str) -> tuple[int, int, int, bytes, bytes] | None:
    parts = value.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return None
    try:
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = base64.b64decode(parts[4], validate=True)
        digest = base64.b64decode(parts[5], validate=True)
    except (ValueError, binascii.Error):
        return None
    if not (2 ** 10 <= n <= 2 ** 20 and 1 <= r <= 32 and 1 <= p <= 16):
        return None
    if len(salt) < 8 or len(digest) < 16:
        return None
    return n, r, p, salt, digest


PASSWORD_HASH_PARSED = _parse_password_hash(APP_PASSWORD_HASH)
_DUMMY_SALT = b"drivedesk-invalid-login"
_DUMMY_DIGEST = hashlib.scrypt(b"invalid-password", salt=_DUMMY_SALT, n=16384, r=8, p=1, dklen=32)
_DUMMY_HASH = (16384, 8, 1, _DUMMY_SALT, _DUMMY_DIGEST)

CONFIG_ERRORS: list[str] = []
if len(SESSION_SECRET) < 32:
    CONFIG_ERRORS.append("SESSION_SECRET must be at least 32 bytes.")
if PASSWORD_HASH_PARSED is None:
    CONFIG_ERRORS.append("APP_PASSWORD_HASH is missing or malformed.")
if not all((GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_REFRESH_TOKEN)):
    CONFIG_ERRORS.append("Google OAuth environment variables are incomplete.")
if GOOGLE_DRIVE_ROOT_FOLDER_ID and not FILE_ID_RE.fullmatch(GOOGLE_DRIVE_ROOT_FOLDER_ID):
    CONFIG_ERRORS.append("GOOGLE_DRIVE_ROOT_FOLDER_ID is invalid.")
if not GOOGLE_DRIVE_ROOT_FOLDER_NAME or len(GOOGLE_DRIVE_ROOT_FOLDER_NAME) > 255:
    CONFIG_ERRORS.append("GOOGLE_DRIVE_ROOT_FOLDER_NAME is invalid.")
if CONFIG_ERRORS:
    log.warning("DriveDesk configuration issues: %s", " ".join(CONFIG_ERRORS))


# ---------------------------------------------------------------------------
# Crypto, validation, request helpers
# ---------------------------------------------------------------------------

def b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64u_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def constant_eq(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def issue_token(payload: dict[str, Any], ttl: int) -> str:
    now = int(time.time())
    body = dict(payload)
    body.setdefault("iat", now)
    body["exp"] = now + ttl
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    encoded = b64u_encode(raw)
    signature = hmac.new(SESSION_SECRET, b"v1." + encoded.encode("ascii"), hashlib.sha256).digest()
    return "v1." + encoded + "." + b64u_encode(signature)


def verify_token(token: str | None) -> dict[str, Any] | None:
    if not token or not SESSION_SECRET:
        return None
    try:
        version, encoded, signature = token.split(".", 2)
        if version != "v1":
            return None
        expected = hmac.new(SESSION_SECRET, b"v1." + encoded.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, b64u_decode(signature)):
            return None
        payload = json.loads(b64u_decode(encoded))
        if not isinstance(payload, dict):
            return None
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return payload
    except Exception:
        return None


def verify_password(password: str) -> bool:
    parsed = PASSWORD_HASH_PARSED or _DUMMY_HASH
    try:
        n, r, p, salt, digest = parsed
        candidate = hashlib.scrypt(
            password.encode("utf-8"), salt=salt, n=n, r=r, p=p,
            dklen=len(digest), maxmem=256 * 1024 * 1024,
        )
        return PASSWORD_HASH_PARSED is not None and hmac.compare_digest(candidate, digest)
    except Exception:
        return False


def session_from_request(request: Request) -> dict[str, Any] | None:
    payload = verify_token(request.cookies.get(SESSION_COOKIE))
    if not payload or payload.get("sub") != APP_USERNAME:
        return None
    return payload


def require_session(request: Request) -> dict[str, Any]:
    payload = session_from_request(request)
    if not payload:
        raise AppError(401, "unauthorized", "Please sign in again.")
    return payload


def _origin_allowed(request: Request) -> bool:
    origin = request.headers.get("origin")
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site and fetch_site not in {"same-origin", "none"}:
        return False
    if not origin:
        return True
    origin = origin.rstrip("/")
    if APP_ORIGIN:
        return constant_eq(origin, APP_ORIGIN)
    host = (request.headers.get("host") or "").strip()
    if not host:
        return False
    proto = (request.headers.get("x-forwarded-proto") or ("https" if COOKIE_SECURE else "http")).split(",")[0].strip()
    return constant_eq(origin, f"{proto}://{host}")


def require_csrf(request: Request, session: dict[str, Any] | None = None, *, require_session: bool = True) -> None:
    if not _origin_allowed(request):
        raise AppError(403, "bad_origin", "This request did not come from the app's origin.")
    if require_session:
        session = session or require_session(request)
    header = request.headers.get("x-csrf-token") or ""
    cookie = request.cookies.get(CSRF_COOKIE) or ""
    if not header or not cookie or not hmac.compare_digest(header, cookie):
        raise AppError(403, "bad_csrf", "The security token is missing or expired. Refresh and try again.")
    if session is not None:
        expected = str(session.get("csrf") or "")
        if not expected or not hmac.compare_digest(header, expected):
            raise AppError(403, "bad_csrf", "The security token is missing or expired. Refresh and try again.")


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for") or ""
    if forwarded:
        return forwarded.split(",")[0].strip()[:100]
    return (getattr(getattr(request, "client", None), "host", "") or "unknown")[:100]


@dataclass
class LoginState:
    failures: int = 0
    locked_until: float = 0.0
    last_failure: float = 0.0


_login_states: dict[str, LoginState] = {}
_login_lock = asyncio.Lock()


def _login_lock_seconds(failures: int) -> int:
    """Return the lock duration for a failure count, or 0 if no lock is due.

    Three failures lock for five minutes. Every further group of three
    failures doubles the duration: 10, 20, 40 minutes, and so on, capped
    at LOGIN_LOCK_MAX.
    """
    if failures < LOGIN_LOCK_STEP or failures % LOGIN_LOCK_STEP:
        return 0
    level = failures // LOGIN_LOCK_STEP
    if level > 30:
        return LOGIN_LOCK_MAX
    return min(LOGIN_LOCK_MAX, LOGIN_LOCK_BASE * (2 ** (level - 1)))


def _format_lock_duration(seconds: int) -> str:
    seconds = max(1, int(seconds))
    if seconds < 60:
        return f"{seconds} second{'s' if seconds != 1 else ''}"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    hours, minutes = divmod(minutes, 60)
    if minutes:
        return f"{hours}h {minutes}m"
    return f"{hours} hour{'s' if hours != 1 else ''}"


def _prune_login_states(now: float) -> None:
    cutoff = now - LOGIN_STATE_TTL
    for key in list(_login_states):
        state = _login_states.get(key)
        if state is None or (state.locked_until <= now and state.last_failure < cutoff):
            _login_states.pop(key, None)
    if len(_login_states) <= 5000:
        return
    ordered = sorted(_login_states.items(), key=lambda item: item[1].last_failure)
    for key, _ in ordered[: len(_login_states) - 5000]:
        _login_states.pop(key, None)


async def check_login_rate(ip: str) -> None:
    now = time.time()
    async with _login_lock:
        state = _login_states.get(ip)
        if state is None:
            return
        if state.last_failure and now - state.last_failure > LOGIN_STATE_TTL:
            _login_states.pop(ip, None)
            return
        if state.locked_until > now:
            retry = max(1, math.ceil(state.locked_until - now))
            raise AppError(
                429,
                "rate_limited",
                f"Too many failed sign-in attempts. Try again in {_format_lock_duration(retry)}.",
                {"Retry-After": str(retry), "X-RateLimit-Remaining": "0"},
            )


async def record_login_failure(ip: str) -> tuple[int, int]:
    """Record a failed login and return (locked_seconds, attempts_remaining)."""
    now = time.time()
    async with _login_lock:
        state = _login_states.get(ip)
        if state is None:
            state = LoginState()
            _login_states[ip] = state
        state.failures += 1
        state.last_failure = now
        locked_for = _login_lock_seconds(state.failures)
        if locked_for:
            state.locked_until = now + locked_for
            remaining = 0
        else:
            remaining = LOGIN_LOCK_STEP - (state.failures % LOGIN_LOCK_STEP)
            state.locked_until = 0.0
        _prune_login_states(now)
        return locked_for, remaining


async def clear_login_failures(ip: str) -> None:
    async with _login_lock:
        _login_states.pop(ip, None)


async def read_body_limited(request: Request, limit: int) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > limit:
                raise AppError(413, "body_too_large", "Request body is too large.")
        except ValueError:
            raise AppError(400, "bad_request", "Invalid Content-Length header.")
    body = await request.body()
    if len(body) > limit:
        raise AppError(413, "body_too_large", "Request body is too large.")
    return body


async def read_json(request: Request, limit: int = 64 * 1024) -> dict[str, Any]:
    body = await read_body_limited(request, limit)
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise AppError(400, "bad_json", "Request body must be valid JSON.")
    if not isinstance(data, dict):
        raise AppError(400, "bad_json", "Request body must be a JSON object.")
    return data


def sanitize_name(value: Any) -> str:
    if not isinstance(value, str):
        raise AppError(400, "bad_name", "A valid name is required.")
    name = unicodedata.normalize("NFC", value).strip()
    if not name or len(name) > 255:
        raise AppError(400, "bad_name", "Names must be between 1 and 255 characters.")
    if name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name:
        raise AppError(400, "bad_name", "That name contains characters DriveDesk does not allow.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise AppError(400, "bad_name", "That name contains control characters.")
    return name


def validate_file_id(value: Any) -> str:
    if not isinstance(value, str) or not FILE_ID_RE.fullmatch(value):
        raise AppError(400, "bad_id", "Invalid file or folder id.")
    return value


def sanitize_mime(value: Any) -> str:
    if isinstance(value, str) and MIME_RE.fullmatch(value):
        return value
    return "application/octet-stream"


def parse_relative_path(value: Any, file_name: str) -> list[str]:
    if value is None or value == "":
        return []
    if not isinstance(value, str) or len(value) > 1024:
        raise AppError(400, "bad_path", "Invalid relative path.")
    raw_parts = value.replace("\\", "/").split("/")
    if len(raw_parts) > 24:
        raise AppError(400, "bad_path", "Folder nesting is too deep.")
    parts: list[str] = []
    for part in raw_parts:
        if part in {"", "."}:
            continue
        if part == "..":
            raise AppError(400, "bad_path", "Relative paths may not contain '..'.")
        parts.append(sanitize_name(part))
    if parts and parts[-1] == file_name:
        parts = parts[:-1]
    return parts


# ---------------------------------------------------------------------------
# Response and cookie helpers
# ---------------------------------------------------------------------------

def json_response(data: Any, status: int = 200, headers: dict[str, str] | None = None) -> Any:
    if FASTAPI_AVAILABLE:
        return JSONResponse(data, status_code=status, headers=headers)
    return MiniJSONResponse(data, status_code=status, headers=headers)


def html_response(content: str, status: int = 200) -> Any:
    if FASTAPI_AVAILABLE:
        return Response(content, status_code=status, media_type="text/html; charset=utf-8")
    return MiniResponse(content, status_code=status, media_type="text/html; charset=utf-8")


def empty_response(status: int = 204, headers: dict[str, str] | None = None) -> Any:
    if FASTAPI_AVAILABLE:
        return Response(status_code=status, headers=headers)
    return MiniResponse(b"", status_code=status, headers=headers)


def stream_response(iterator: Any, status: int = 200, media_type: str = "application/octet-stream", headers: dict[str, str] | None = None) -> Any:
    if FASTAPI_AVAILABLE:
        return StreamingResponse(iterator, status_code=status, media_type=media_type, headers=headers)
    return MiniStreamingResponse(iterator, status_code=status, media_type=media_type, headers=headers)


def set_auth_cookies(response: Any, session_token: str, csrf: str) -> None:
    response.set_cookie(SESSION_COOKIE, session_token, max_age=SESSION_TTL, path="/", secure=COOKIE_SECURE, httponly=True, samesite="strict")
    response.set_cookie(CSRF_COOKIE, csrf, max_age=SESSION_TTL, path="/", secure=COOKIE_SECURE, httponly=False, samesite="strict")


def clear_auth_cookies(response: Any) -> None:
    if FASTAPI_AVAILABLE:
        response.delete_cookie(SESSION_COOKIE, path="/", secure=COOKIE_SECURE, httponly=True, samesite="strict")
        response.delete_cookie(CSRF_COOKIE, path="/", secure=COOKIE_SECURE, httponly=False, samesite="strict")
    else:
        response.delete_cookie(SESSION_COOKIE, path="/", secure=COOKIE_SECURE, httponly=True)
        response.delete_cookie(CSRF_COOKIE, path="/", secure=COOKIE_SECURE, httponly=False)


def set_upload_cookie(response: Any, upload_id: str, token: str) -> None:
    response.set_cookie(UPLOAD_COOKIE_PREFIX + upload_id, token, max_age=UPLOAD_TTL, path="/api/uploads", secure=COOKIE_SECURE, httponly=True, samesite="strict")


def clear_upload_cookie(response: Any, upload_id: str) -> None:
    if FASTAPI_AVAILABLE:
        response.delete_cookie(UPLOAD_COOKIE_PREFIX + upload_id, path="/api/uploads", secure=COOKIE_SECURE, httponly=True, samesite="strict")
    else:
        response.delete_cookie(UPLOAD_COOKIE_PREFIX + upload_id, path="/api/uploads", secure=COOKIE_SECURE, httponly=True)


def new_csrf() -> str:
    return secrets.token_urlsafe(32)


# ---------------------------------------------------------------------------
# App object
# ---------------------------------------------------------------------------

if FASTAPI_AVAILABLE:
    app = FastAPI(title="DriveDesk", docs_url=None, redoc_url=None, openapi_url=None)
else:
    app = MiniApp()


# ---------------------------------------------------------------------------
# Google Drive client (stdlib only)
# ---------------------------------------------------------------------------

FILE_META_FIELDS = (
    "id,name,mimeType,size,modifiedTime,createdTime,parents,trashed,"
    "shortcutDetails(targetId,targetMimeType),imageMediaMetadata(width,height),"
    "videoMediaMetadata(width,height,durationMillis)"
)

_access_token: str | None = None
_access_token_expires = 0.0
_token_lock = asyncio.Lock()
_root_id: str | None = None
_root_lock = asyncio.Lock()
_telemetry_cache: dict[str, Any] | None = None
_telemetry_cache_at = 0.0
_telemetry_lock = asyncio.Lock()


def _require_google_config() -> None:
    missing = [name for name, value in (
        ("GOOGLE_CLIENT_ID", GOOGLE_CLIENT_ID),
        ("GOOGLE_CLIENT_SECRET", GOOGLE_CLIENT_SECRET),
        ("GOOGLE_REFRESH_TOKEN", GOOGLE_REFRESH_TOKEN),
    ) if not value]
    if missing:
        raise AppError(503, "not_configured", "Google Drive is not configured on the server yet.")


def _google_http_sync(method: str, url: str, headers: dict[str, str], data: bytes | None, timeout: int) -> tuple[int, dict[str, str], bytes]:
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, {k.lower(): v for k, v in response.headers.items()}, response.read()
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except Exception:
            body = b""
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, body
    except urllib.error.URLError as exc:
        raise AppError(502, "drive_unreachable", "Could not reach Google Drive. Try again.") from exc


async def _http_request(method: str, url: str, headers: dict[str, str], data: bytes | None = None, timeout: int = 60) -> tuple[int, dict[str, str], bytes]:
    return await asyncio.to_thread(_google_http_sync, method, url, headers, data, timeout)


async def get_access_token(force: bool = False) -> str:
    global _access_token, _access_token_expires
    _require_google_config()
    async with _token_lock:
        if not force and _access_token and _access_token_expires > time.time() + 60:
            return _access_token
        form = urllib.parse.urlencode({
            "client_id": GOOGLE_CLIENT_ID,
            "client_secret": GOOGLE_CLIENT_SECRET,
            "refresh_token": GOOGLE_REFRESH_TOKEN,
            "grant_type": "refresh_token",
        }).encode("utf-8")
        status, _, raw = await _http_request(
            "POST", TOKEN_URL,
            {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            form, 30,
        )
        if status != 200:
            log.warning("Google token refresh failed with status %s", status)
            raise AppError(502, "google_auth_failed", "Google authorization failed. Re-check the OAuth environment variables.")
        try:
            payload = json.loads(raw.decode("utf-8"))
            token = payload["access_token"]
            expires = int(payload.get("expires_in", 3600))
        except Exception as exc:
            raise AppError(502, "google_auth_failed", "Google returned an invalid authorization response.") from exc
        _access_token = token
        _access_token_expires = time.time() + max(60, expires - 30)
        return token


async def google_request(method: str, url: str, headers: dict[str, str] | None = None, data: bytes | None = None, timeout: int = 60) -> tuple[int, dict[str, str], bytes]:
    token = await get_access_token()
    request_headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if headers:
        request_headers.update(headers)
    status, response_headers, body = await _http_request(method, url, request_headers, data, timeout)
    if status == 401:
        token = await get_access_token(force=True)
        request_headers["Authorization"] = f"Bearer {token}"
        status, response_headers, body = await _http_request(method, url, request_headers, data, timeout)
    return status, response_headers, body


def _raise_google_error(status: int, raw: bytes) -> None:
    detail = ""
    try:
        payload = json.loads(raw.decode("utf-8"))
        detail = str((payload.get("error") or {}).get("message") or "")[:300]
    except Exception:
        pass
    log.warning("Google Drive API error status=%s detail=%s", status, detail)
    if status == 404:
        raise AppError(404, "not_found", "That item was not found in Drive.")
    if status == 403:
        if "rate" in detail.lower() or "quota" in detail.lower():
            raise AppError(429, "drive_rate_limited", "Google Drive is rate limiting requests. Try again shortly.")
        raise AppError(403, "drive_forbidden", "Google Drive denied access to that item.")
    if status == 429:
        raise AppError(429, "drive_rate_limited", "Google Drive is rate limiting requests. Try again shortly.")
    if status >= 500:
        raise AppError(502, "drive_error", "Google Drive is temporarily unavailable. Try again.")
    raise AppError(502, "drive_error", "Google Drive could not complete that request.")


def _drive_url(path: str) -> str:
    return DRIVE_API + (path if path.startswith("/") else "/" + path)


async def google_json(method: str, path: str, *, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, timeout: int = 60) -> dict[str, Any]:
    _require_google_config()
    url = _drive_url(path)
    if params:
        clean = {k: str(v) for k, v in params.items() if v is not None}
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(clean)
    headers: dict[str, str] = {"Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json; charset=UTF-8"
        data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    status, _, raw = await google_request(method, url, headers, data, timeout)
    if status >= 400:
        _raise_google_error(status, raw)
    if not raw:
        return {}
    try:
        payload = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise AppError(502, "drive_error", "Google Drive returned an invalid response.") from exc
    return payload if isinstance(payload, dict) else {}


async def get_file_meta(file_id: str) -> dict[str, Any]:
    file_id = validate_file_id(file_id)
    return await google_json(
        "GET", f"/files/{urllib.parse.quote(file_id, safe='')}",
        params={"fields": FILE_META_FIELDS, "supportsAllDrives": "true"},
    )


async def get_root_id() -> str:
    global _root_id
    if _root_id:
        return _root_id
    async with _root_lock:
        if _root_id:
            return _root_id
        if GOOGLE_DRIVE_ROOT_FOLDER_ID:
            _root_id = GOOGLE_DRIVE_ROOT_FOLDER_ID
            return _root_id
        name = sanitize_name(GOOGLE_DRIVE_ROOT_FOLDER_NAME)
        escaped = name.replace("\\", "\\\\").replace("'", "\\'")
        query = f"name = '{escaped}' and 'root' in parents and mimeType = '{FOLDER_MIME}' and trashed = false"
        found = await google_json("GET", "/files", params={
            "q": query, "fields": "files(id,name,mimeType)", "pageSize": "10",
            "supportsAllDrives": "true",
        })
        files = found.get("files") or []
        if files:
            _root_id = validate_file_id(files[0].get("id"))
            return _root_id
        created = await google_json("POST", "/files", params={"fields": "id,name,mimeType", "supportsAllDrives": "true"}, body={
            "name": name, "mimeType": FOLDER_MIME, "parents": ["root"],
        })
        _root_id = validate_file_id(created.get("id"))
        return _root_id


async def assert_in_root(file_id: str, *, allow_root: bool = False, expected_folder: bool = False) -> dict[str, Any]:
    file_id = validate_file_id(file_id)
    root_id = await get_root_id()
    meta = await get_file_meta(file_id)
    if meta.get("trashed"):
        raise AppError(404, "not_found", "That item is in the trash.")
    if expected_folder and meta.get("mimeType") != FOLDER_MIME:
        raise AppError(400, "not_a_folder", "That item is not a folder.")
    if file_id == root_id:
        if allow_root:
            return meta
        raise AppError(403, "root_protected", "The app's root folder cannot be changed here.")
    seen: set[str] = set()
    current = meta
    for _ in range(64):
        current_id = str(current.get("id") or "")
        if current_id == root_id:
            return meta
        if current_id in seen:
            break
        seen.add(current_id)
        parents = current.get("parents") or []
        if not parents:
            break
        parent_id = str(parents[0])
        if not FILE_ID_RE.fullmatch(parent_id):
            break
        current = await get_file_meta(parent_id)
        if current.get("trashed"):
            break
    raise AppError(403, "outside_root", "That item is outside the app's Drive folder.")


# ---------------------------------------------------------------------------
# Drive telemetry
# ---------------------------------------------------------------------------

def _as_int(value: Any) -> int | None:
    try:
        if value is None or value == "":
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def _utc_iso(timestamp: float | None = None) -> str:
    moment = (
        datetime.fromtimestamp(timestamp, timezone.utc)
        if timestamp is not None
        else datetime.now(timezone.utc)
    )
    return moment.isoformat(timespec="seconds").replace("+00:00", "Z")


async def _scan_root_telemetry(root_id: str) -> dict[str, Any]:
    """Walk the app folder and return bounded file/folder/size totals."""
    started = time.monotonic()
    queue: deque[str] = deque([root_id])
    visited: set[str] = set()
    files = folders = items = total_bytes = 0
    latest_modified = ""
    truncated = False

    while queue:
        if (
            time.monotonic() - started > TELEMETRY_TIME_BUDGET
            or items >= TELEMETRY_MAX_ITEMS
            or len(visited) >= TELEMETRY_MAX_FOLDERS
        ):
            truncated = True
            break
        folder_id = queue.popleft()
        if folder_id in visited:
            continue
        visited.add(folder_id)
        page_token: str | None = None
        while True:
            data = await google_json("GET", "/files", params={
                "q": f"'{folder_id}' in parents and trashed = false",
                "fields": "nextPageToken,files(id,mimeType,size,modifiedTime)",
                "pageSize": "1000",
                "pageToken": page_token,
                "supportsAllDrives": "true",
            })
            for item in data.get("files") or []:
                items += 1
                mime = str(item.get("mimeType") or "")
                if mime == FOLDER_MIME:
                    folders += 1
                    child = str(item.get("id") or "")
                    if child and child not in visited:
                        queue.append(child)
                else:
                    files += 1
                    total_bytes += _as_int(item.get("size")) or 0
                modified = str(item.get("modifiedTime") or "")
                if modified > latest_modified:
                    latest_modified = modified
                if items >= TELEMETRY_MAX_ITEMS:
                    truncated = True
                    break
            page_token = data.get("nextPageToken")
            if truncated or not page_token:
                break
            if time.monotonic() - started > TELEMETRY_TIME_BUDGET:
                truncated = True
                break

    return {
        "files": files,
        "folders": folders,
        "items": items,
        "bytes": total_bytes,
        "latestModified": latest_modified or None,
        "truncated": truncated,
        "foldersScanned": len(visited),
        "elapsedMs": int((time.monotonic() - started) * 1000),
    }


def _invalidate_telemetry() -> None:
    global _telemetry_cache, _telemetry_cache_at
    _telemetry_cache = None
    _telemetry_cache_at = 0.0


async def _build_telemetry(force: bool = False) -> dict[str, Any]:
    global _telemetry_cache, _telemetry_cache_at
    now = time.time()
    if not force and _telemetry_cache is not None and now - _telemetry_cache_at < TELEMETRY_TTL:
        cached = dict(_telemetry_cache)
        cached["cached"] = True
        cached["ageSeconds"] = int(max(0, now - _telemetry_cache_at))
        return cached

    async with _telemetry_lock:
        now = time.time()
        if not force and _telemetry_cache is not None and now - _telemetry_cache_at < TELEMETRY_TTL:
            cached = dict(_telemetry_cache)
            cached["cached"] = True
            cached["ageSeconds"] = int(max(0, now - _telemetry_cache_at))
            return cached

        warnings: list[str] = []
        configured = bool(GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET and GOOGLE_REFRESH_TOKEN)
        about: dict[str, Any] = {}
        if configured:
            try:
                about = await google_json("GET", "/about", params={
                    "fields": (
                        "user(displayName,emailAddress),"
                        "storageQuota(limit,usage,usageInDrive,usageInDriveTrash),"
                        "maxUploadSize"
                    ),
                })
            except AppError as exc:
                warnings.append(exc.message)
        else:
            warnings.append("Google Drive is not configured on the server yet.")

        root: dict[str, Any] = {}
        root_id = ""
        totals: dict[str, Any] = {
            "files": 0,
            "folders": 0,
            "items": 0,
            "bytes": 0,
            "latestModified": None,
            "truncated": False,
            "foldersScanned": 0,
            "elapsedMs": 0,
        }
        if configured:
            try:
                root_id = await get_root_id()
                root = await get_file_meta(root_id)
                totals = await _scan_root_telemetry(root_id)
            except AppError as exc:
                warnings.append(exc.message)

        user = about.get("user") or {}
        quota = about.get("storageQuota") or {}
        result = {
            "configured": configured,
            "account": {
                "displayName": str(user.get("displayName") or ""),
                "emailAddress": str(user.get("emailAddress") or ""),
            },
            "storage": {
                "limit": _as_int(quota.get("limit")),
                "usage": _as_int(quota.get("usage")) or 0,
                "usageInDrive": _as_int(quota.get("usageInDrive")) or 0,
                "usageInDriveTrash": _as_int(quota.get("usageInDriveTrash")) or 0,
                "maxUploadSize": _as_int(about.get("maxUploadSize")),
            },
            "root": {
                "id": root_id,
                "name": str(root.get("name") or GOOGLE_DRIVE_ROOT_FOLDER_NAME),
                "createdTime": root.get("createdTime"),
                "modifiedTime": root.get("modifiedTime"),
            },
            "totals": totals,
            "app": {
                "backend": "fastapi" if FASTAPI_AVAILABLE else "asgi-fallback",
                "scope": DRIVE_SCOPE,
                "rootEnforced": True,
                "sessionTtl": SESSION_TTL,
                "chunkSize": CHUNK_SIZE,
                "maxUploadBytes": MAX_UPLOAD_BYTES,
                "loginLock": {
                    "afterFailures": LOGIN_LOCK_STEP,
                    "baseSeconds": LOGIN_LOCK_BASE,
                    "maxSeconds": LOGIN_LOCK_MAX,
                },
                "telemetry": {
                    "ttlSeconds": TELEMETRY_TTL,
                    "itemCap": TELEMETRY_MAX_ITEMS,
                    "folderCap": TELEMETRY_MAX_FOLDERS,
                },
                "serverTime": _utc_iso(),
            },
            "warnings": warnings,
            "refreshedAt": _utc_iso(),
            "cached": False,
            "ageSeconds": 0,
        }
        _telemetry_cache = result
        _telemetry_cache_at = time.time()
        return result


def _extension(name: str) -> str:
    try:
        suffix = Path(name).suffix
        return suffix.lower()[:16] if suffix else ""
    except Exception:
        return ""


def map_item(meta: dict[str, Any]) -> dict[str, Any]:
    mime = str(meta.get("mimeType") or "application/octet-stream")
    name = str(meta.get("name") or "Untitled")
    is_folder = mime == FOLDER_MIME
    is_google_app = mime.startswith(GOOGLE_APPS_PREFIX)
    is_shortcut = mime == SHORTCUT_MIME
    is_image = mime in IMAGE_MIMES
    size_raw = meta.get("size")
    try:
        size = int(size_raw) if size_raw is not None else None
    except (TypeError, ValueError):
        size = None
    return {
        "id": str(meta.get("id") or ""),
        "name": name,
        "mimeType": mime,
        "size": size,
        "modifiedTime": meta.get("modifiedTime"),
        "createdTime": meta.get("createdTime"),
        "isFolder": is_folder,
        "isImage": is_image,
        "isGoogleApp": is_google_app and not is_folder,
        "isShortcut": is_shortcut,
        "canPreview": is_image,
        "canDownload": not is_folder and not is_google_app and not is_shortcut,
        "extension": _extension(name),
        "image": meta.get("imageMediaMetadata"),
        "video": meta.get("videoMediaMetadata"),
    }


def _escape_query(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


async def get_or_create_folder(parent_id: str, name: str) -> str:
    escaped = _escape_query(name)
    query = f"name = '{escaped}' and '{parent_id}' in parents and mimeType = '{FOLDER_MIME}' and trashed = false"
    found = await google_json("GET", "/files", params={
        "q": query, "fields": "files(id,name,mimeType)", "pageSize": "10",
        "supportsAllDrives": "true",
    })
    files = found.get("files") or []
    if files:
        return validate_file_id(files[0].get("id"))
    created = await google_json("POST", "/files", params={"fields": "id,name,mimeType", "supportsAllDrives": "true"}, body={
        "name": name, "mimeType": FOLDER_MIME, "parents": [parent_id],
    })
    return validate_file_id(created.get("id"))


# ---------------------------------------------------------------------------
# Portfolio GitHub stats (merged from the standalone portfolio API)
# ---------------------------------------------------------------------------

_github_languages_cache: dict[str, Any] = {"languages": {}, "timestamp": 0.0}


def _github_headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github.v3+json",
        "User-Agent": "DriveDesk/1.0 (+https://zacode123.vercel.app)",
    }
    if GITHUB_TOKEN:
        headers["Authorization"] = f"token {GITHUB_TOKEN}"
    return headers


def _github_request_sync(url: str) -> tuple[int, Any]:
    request = urllib.request.Request(url, headers=_github_headers(), method="GET")
    try:
        with urllib.request.urlopen(request, timeout=GITHUB_TIMEOUT) as response:
            status = int(getattr(response, "status", 200))
            raw = response.read()
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        raw = exc.read() if hasattr(exc, "read") else b""
    except Exception:
        return 0, None
    if not raw:
        return status, None
    try:
        return status, json.loads(raw.decode("utf-8"))
    except Exception:
        return status, None


async def _github_get(url: str) -> tuple[int, Any]:
    return await asyncio.to_thread(_github_request_sync, url)


def _cors_headers(request: Any) -> dict[str, str]:
    headers = getattr(request, "headers", None)
    origin = str(headers.get("origin") or "").strip() if headers is not None else ""
    if origin and origin in GITHUB_ALLOWED_ORIGINS:
        return {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Methods": "GET, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type, Accept",
            "Access-Control-Allow-Credentials": "true",
            "Access-Control-Max-Age": "86400",
            "Vary": "Origin",
        }
    return {"Vary": "Origin"}


async def _github_languages(repos: list[Any]) -> dict[str, int]:
    now = time.time()
    cached = _github_languages_cache.get("languages") or {}
    cached_at = float(_github_languages_cache.get("timestamp") or 0)
    if cached_at and now - cached_at < GITHUB_CACHE_TTL:
        return dict(cached)

    names = [str(repo.get("name")) for repo in repos if isinstance(repo, dict) and repo.get("name")]
    counts: dict[str, int] = {}
    semaphore = asyncio.Semaphore(8)
    owner = urllib.parse.quote(GITHUB_USERNAME, safe="")

    async def collect(name: str) -> None:
        async with semaphore:
            url = f"{GITHUB_API}/repos/{owner}/{urllib.parse.quote(name, safe='')}/languages"
            status, data = await _github_get(url)
        if status == 200 and isinstance(data, dict):
            for language in data.keys():
                counts[str(language)] = counts.get(str(language), 0) + 1

    if names:
        await asyncio.gather(*(collect(name) for name in names))

    ordered = dict(sorted(counts.items(), key=lambda item: item[1], reverse=True))
    _github_languages_cache["languages"] = ordered
    _github_languages_cache["timestamp"] = now
    return dict(ordered)


async def _build_github_stats() -> dict[str, Any]:
    stats: dict[str, Any] = {
        "followers": 0,
        "public_repos": 0,
        "total_stars": 0,
        "total_forks": 0,
        "languages": {},
    }
    if not GITHUB_USERNAME:
        stats["error"] = "GitHub username is not configured."
        return stats

    owner = urllib.parse.quote(GITHUB_USERNAME, safe="")
    status, user = await _github_get(f"{GITHUB_API}/users/{owner}")
    if status != 200 or not isinstance(user, dict):
        stats["error"] = "GitHub user lookup failed."
        return stats
    stats["followers"] = int(user.get("followers") or 0)
    stats["public_repos"] = int(user.get("public_repos") or 0)

    status, repos = await _github_get(f"{GITHUB_API}/users/{owner}/repos?per_page=100&type=owner&sort=updated")
    if status != 200 or not isinstance(repos, list):
        stats["error"] = "GitHub repository lookup failed."
        return stats

    total_stars = 0
    total_forks = 0
    for repo in repos:
        if not isinstance(repo, dict):
            continue
        total_stars += int(repo.get("stargazers_count") or 0)
        total_forks += int(repo.get("forks_count") or 0)
    stats["total_stars"] = total_stars
    stats["total_forks"] = total_forks
    stats["languages"] = await _github_languages(repos)
    return stats


# ---------------------------------------------------------------------------
# Auth and session routes
# ---------------------------------------------------------------------------

@app.get("/api/session")
async def api_session(request: Request):
    payload = session_from_request(request)
    if payload:
        csrf = str(payload.get("csrf") or "")
        response = json_response({"authenticated": True, "username": APP_USERNAME})
        if csrf and request.cookies.get(CSRF_COOKIE) != csrf:
            response.set_cookie(CSRF_COOKIE, csrf, max_age=SESSION_TTL, path="/", secure=COOKIE_SECURE, httponly=False, samesite="strict")
        return response
    response = json_response({"authenticated": False})
    if request.cookies.get(SESSION_COOKIE):
        clear_auth_cookies(response)
    csrf = request.cookies.get(CSRF_COOKIE) or ""
    if len(csrf) < 32:
        csrf = new_csrf()
        response.set_cookie(CSRF_COOKIE, csrf, max_age=SESSION_TTL, path="/", secure=COOKIE_SECURE, httponly=False, samesite="strict")
    return response


@app.get("/api/telemetry")
async def api_telemetry(request: Request):
    require_session(request)
    force = (request.query_params.get("refresh") or "").strip().lower() in {"1", "true", "yes"}
    return json_response(await _build_telemetry(force))


@app.post("/api/login")
async def api_login(request: Request):
    if PASSWORD_HASH_PARSED is None or len(SESSION_SECRET) < 32:
        raise AppError(503, "not_configured", "Sign-in is not configured on the server yet.")
    ip = client_ip(request)
    await check_login_rate(ip)
    require_csrf(request, require_session=False)
    data = await read_json(request, 8 * 1024)
    username = data.get("username")
    password = data.get("password")
    if not isinstance(username, str) or not isinstance(password, str) or len(username) > 200 or len(password) > 1024:
        raise AppError(400, "bad_credentials", "Enter your username and password.")
    username_ok = constant_eq(username, APP_USERNAME)
    password_ok = verify_password(password)
    if not (username_ok and password_ok):
        locked_for, remaining = await record_login_failure(ip)
        await asyncio.sleep(0.18)
        if locked_for:
            raise AppError(
                429,
                "rate_limited",
                f"Too many failed sign-in attempts. Try again in {_format_lock_duration(locked_for)}.",
                {"Retry-After": str(locked_for), "X-RateLimit-Remaining": "0"},
            )
        raise AppError(
            401,
            "invalid_credentials",
            f"The username or password is incorrect. {remaining} attempt{'s' if remaining != 1 else ''} left before a temporary lock.",
            {"X-RateLimit-Remaining": str(remaining)},
        )
    await clear_login_failures(ip)
    csrf = new_csrf()
    token = issue_token({"sub": APP_USERNAME, "csrf": csrf, "jti": secrets.token_urlsafe(12)}, SESSION_TTL)
    response = json_response({"ok": True, "username": APP_USERNAME, "csrf_token": csrf})
    set_auth_cookies(response, token, csrf)
    return response


@app.post("/api/logout")
async def api_logout(request: Request):
    session = session_from_request(request)
    require_csrf(request, session, require_session=session is not None)
    response = json_response({"ok": True})
    clear_auth_cookies(response)
    return response


@app.get("/")
@app.get("/index.html")
async def index_page(request: Request):
    try:
        content = INDEX_PATH.read_text(encoding="utf-8")
    except OSError:
        log.exception("index.html could not be read")
        raise AppError(500, "frontend_missing", "The frontend file is missing from the deployment.")
    return html_response(content)


@app.get("/favicon.ico")
async def favicon(request: Request):
    return html_response("", status=204)


# ---------------------------------------------------------------------------
# Drive listing, search, metadata routes
# ---------------------------------------------------------------------------

async def _parent_id(request: Request, field: str = "parent_id") -> str:
    value = request.query_params.get(field) or ""
    if value:
        value = validate_file_id(value)
    return value or await get_root_id()


def _page_token(request: Request) -> str | None:
    token = request.query_params.get("page_token") or ""
    if not token:
        return None
    if len(token) > 2048 or any(ch.isspace() for ch in token):
        raise AppError(400, "bad_page_token", "Invalid page token.")
    return token


@app.get("/api/files")
async def api_list_files(request: Request):
    require_session(request)
    parent_id = await _parent_id(request)
    parent = await assert_in_root(parent_id, allow_root=True, expected_folder=True)
    query = f"'{parent_id}' in parents and trashed = false"
    data = await google_json("GET", "/files", params={
        "q": query,
        "fields": f"nextPageToken,files({FILE_META_FIELDS})",
        "pageSize": "100",
        "pageToken": _page_token(request),
        "orderBy": "folder,name_natural",
        "supportsAllDrives": "true",
    })
    return json_response({
        "items": [map_item(item) for item in (data.get("files") or [])],
        "nextPageToken": data.get("nextPageToken"),
        "parent": {"id": parent_id, "name": parent.get("name") or "My Drive"},
        "rootId": await get_root_id(),
    })


@app.get("/api/path")
async def api_path(request: Request):
    require_session(request)
    root_id = await get_root_id()
    folder_id = request.query_params.get("folder_id") or root_id
    folder_id = validate_file_id(folder_id)
    current = await assert_in_root(folder_id, allow_root=True, expected_folder=True)
    chain: list[dict[str, str]] = []
    seen: set[str] = set()
    for _ in range(64):
        current_id = str(current.get("id") or "")
        if not current_id or current_id in seen:
            break
        seen.add(current_id)
        chain.append({"id": current_id, "name": str(current.get("name") or "Folder")})
        if current_id == root_id:
            break
        parents = current.get("parents") or []
        if not parents:
            break
        current = await get_file_meta(str(parents[0]))
    if not chain or chain[-1]["id"] != root_id:
        raise AppError(403, "outside_root", "That folder is outside the app's Drive folder.")
    chain.reverse()
    return json_response({"path": chain, "rootId": root_id})


@app.get("/api/search")
async def api_search(request: Request):
    require_session(request)
    parent_id = await _parent_id(request)
    await assert_in_root(parent_id, allow_root=True, expected_folder=True)
    raw_query = (request.query_params.get("q") or "").strip()
    if not raw_query:
        return json_response({"items": [], "query": ""})
    if len(raw_query) > 100:
        raise AppError(400, "bad_query", "Search terms must be 100 characters or fewer.")
    escaped = _escape_query(raw_query)
    query = f"name contains '{escaped}' and '{parent_id}' in parents and trashed = false"
    data = await google_json("GET", "/files", params={
        "q": query,
        "fields": f"files({FILE_META_FIELDS})",
        "pageSize": "100",
        "orderBy": "folder,name_natural",
        "supportsAllDrives": "true",
    })
    return json_response({"items": [map_item(item) for item in (data.get("files") or [])], "query": raw_query})


# ---------------------------------------------------------------------------
# Mutations
# ---------------------------------------------------------------------------

@app.post("/api/folders")
async def api_create_folder(request: Request):
    session = require_session(request)
    require_csrf(request, session)
    data = await read_json(request)
    parent_id = data.get("parent_id") or await get_root_id()
    parent_id = validate_file_id(parent_id)
    await assert_in_root(parent_id, allow_root=True, expected_folder=True)
    name = sanitize_name(data.get("name"))
    escaped = _escape_query(name)
    duplicate = await google_json("GET", "/files", params={
        "q": f"name = '{escaped}' and '{parent_id}' in parents and mimeType = '{FOLDER_MIME}' and trashed = false",
        "fields": "files(id,name)", "pageSize": "1", "supportsAllDrives": "true",
    })
    if duplicate.get("files"):
        raise AppError(409, "duplicate", "A folder with that name already exists here.")
    created = await google_json("POST", "/files", params={"fields": FILE_META_FIELDS, "supportsAllDrives": "true"}, body={
        "name": name, "mimeType": FOLDER_MIME, "parents": [parent_id],
    })
    _invalidate_telemetry()
    return json_response({"item": map_item(created)}, status=201)


@app.patch("/api/files/{file_id}")
async def api_rename(request: Request):
    session = require_session(request)
    require_csrf(request, session)
    file_id = validate_file_id(request.path_params.get("file_id"))
    await assert_in_root(file_id)
    data = await read_json(request)
    name = sanitize_name(data.get("name"))
    updated = await google_json("PATCH", f"/files/{urllib.parse.quote(file_id, safe='')}", params={
        "fields": FILE_META_FIELDS, "supportsAllDrives": "true",
    }, body={"name": name})
    _invalidate_telemetry()
    return json_response({"item": map_item(updated)})


@app.delete("/api/files/{file_id}")
async def api_delete(request: Request):
    session = require_session(request)
    require_csrf(request, session)
    file_id = validate_file_id(request.path_params.get("file_id"))
    await assert_in_root(file_id)
    await google_json("PATCH", f"/files/{urllib.parse.quote(file_id, safe='')}", params={
        "fields": "id", "supportsAllDrives": "true",
    }, body={"trashed": True})
    _invalidate_telemetry()
    return json_response({"ok": True, "id": file_id})


@app.post("/api/files/delete")
async def api_bulk_delete(request: Request):
    session = require_session(request)
    require_csrf(request, session)
    data = await read_json(request)
    ids = data.get("ids")
    if not isinstance(ids, list) or not ids or len(ids) > 100:
        raise AppError(400, "bad_ids", "Select between 1 and 100 items.")
    clean_ids: list[str] = []
    for value in ids:
        clean_ids.append(validate_file_id(value))
    clean_ids = list(dict.fromkeys(clean_ids))
    for file_id in clean_ids:
        await assert_in_root(file_id)
    for file_id in clean_ids:
        await google_json("PATCH", f"/files/{urllib.parse.quote(file_id, safe='')}", params={
            "fields": "id", "supportsAllDrives": "true",
        }, body={"trashed": True})
    _invalidate_telemetry()
    return json_response({"ok": True, "count": len(clean_ids)})


# ---------------------------------------------------------------------------
# Download and preview routes
# ---------------------------------------------------------------------------

def _content_disposition(kind: str, name: str) -> str:
    try:
        safe = sanitize_name(name)
    except AppError:
        safe = "download"
    fallback = re.sub(r"[^A-Za-z0-9._ -]", "_", safe).strip()[:120] or "download"
    encoded = urllib.parse.quote(safe, safe="")
    return f'{kind}; filename="{fallback}"; filename*=UTF-8\'\'{encoded}'


async def _open_drive_stream(file_id: str) -> Any:
    token = await get_access_token()
    url = f"{DRIVE_API}/files/{urllib.parse.quote(file_id, safe='')}?alt=media&supportsAllDrives=true"
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "*/*"})
    try:
        return await asyncio.to_thread(urllib.request.urlopen, request, timeout=120)
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except Exception:
            body = b""
        _raise_google_error(exc.code, body)
    except urllib.error.URLError as exc:
        raise AppError(502, "drive_unreachable", "Could not reach Google Drive. Try again.") from exc


def _iter_response(response: Any) -> Iterator[bytes]:
    try:
        while True:
            chunk = response.read(64 * 1024)
            if not chunk:
                break
            yield chunk
    finally:
        try:
            response.close()
        except Exception:
            pass


def _downloadable(meta: dict[str, Any]) -> bool:
    mime = str(meta.get("mimeType") or "")
    return mime not in {FOLDER_MIME, SHORTCUT_MIME} and not mime.startswith(GOOGLE_APPS_PREFIX)


@app.get("/api/files/{file_id}/download")
async def api_download(request: Request):
    require_session(request)
    file_id = validate_file_id(request.path_params.get("file_id"))
    meta = await assert_in_root(file_id)
    if not _downloadable(meta):
        raise AppError(400, "not_downloadable", "Folders, shortcuts, and Google Docs cannot be downloaded directly.")
    response = await _open_drive_stream(file_id)
    headers = {"Content-Disposition": _content_disposition("attachment", str(meta.get("name") or "download"))}
    length = response.headers.get("Content-Length")
    if length and length.isdigit():
        headers["Content-Length"] = length
    return stream_response(_iter_response(response), media_type="application/octet-stream", headers=headers)


@app.get("/api/files/{file_id}/preview")
async def api_preview(request: Request):
    require_session(request)
    file_id = validate_file_id(request.path_params.get("file_id"))
    meta = await assert_in_root(file_id)
    mime = str(meta.get("mimeType") or "")
    if mime not in IMAGE_MIMES:
        raise AppError(400, "not_previewable", "Only raster images can be previewed.")
    response = await _open_drive_stream(file_id)
    headers = {"Content-Disposition": _content_disposition("inline", str(meta.get("name") or "image"))}
    length = response.headers.get("Content-Length")
    if length and length.isdigit():
        headers["Content-Length"] = length
    return stream_response(_iter_response(response), media_type=mime, headers=headers)


def _unique_zip_name(name: str, used: set[str]) -> str:
    try:
        clean = sanitize_name(name)
    except AppError:
        clean = "file"
    candidate = clean
    counter = 2
    while candidate.casefold() in used:
        stem, dot, suffix = clean.rpartition(".")
        candidate = f"{stem} ({counter}).{suffix}" if dot and stem else f"{clean} ({counter})"
        counter += 1
    used.add(candidate.casefold())
    return candidate


def _build_zip_sync(metas: list[dict[str, Any]], token: str) -> Any:
    tmp = tempfile.TemporaryFile()
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
            used: set[str] = set()
            for meta in metas:
                file_id = str(meta.get("id") or "")
                name = _unique_zip_name(str(meta.get("name") or "file"), used)
                url = f"{DRIVE_API}/files/{urllib.parse.quote(file_id, safe='')}?alt=media&supportsAllDrives=true"
                request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "*/*"})
                try:
                    with urllib.request.urlopen(request, timeout=120) as response:
                        with archive.open(name, "w") as target:
                            shutil.copyfileobj(response, target, 64 * 1024)
                except urllib.error.HTTPError as exc:
                    body = exc.read() if hasattr(exc, "read") else b""
                    _raise_google_error(exc.code, body)
                except urllib.error.URLError as exc:
                    raise AppError(502, "drive_unreachable", "Could not reach Google Drive. Try again.") from exc
        size = tmp.tell()
        tmp.seek(0)
        return tmp, size
    except Exception:
        tmp.close()
        raise


def _iter_file(file_obj: Any) -> Iterator[bytes]:
    try:
        while True:
            chunk = file_obj.read(64 * 1024)
            if not chunk:
                break
            yield chunk
    finally:
        try:
            file_obj.close()
        except Exception:
            pass


@app.post("/api/files/download-zip")
async def api_download_zip(request: Request):
    session = require_session(request)
    require_csrf(request, session)
    data = await read_json(request)
    ids = data.get("ids")
    if not isinstance(ids, list) or not ids or len(ids) > 100:
        raise AppError(400, "bad_ids", "Select between 1 and 100 files.")
    clean_ids = list(dict.fromkeys(validate_file_id(value) for value in ids))
    metas: list[dict[str, Any]] = []
    total = 0
    for file_id in clean_ids:
        meta = await assert_in_root(file_id)
        if not _downloadable(meta):
            raise AppError(400, "not_downloadable", "The selection contains an item that cannot be downloaded.")
        try:
            total += int(meta.get("size") or 0)
        except (TypeError, ValueError):
            pass
        metas.append(meta)
    if total > 250 * 1024 * 1024:
        raise AppError(413, "zip_too_large", "The selected files are too large for one ZIP. Download them individually.")
    token = await get_access_token()
    tmp, size = await asyncio.to_thread(_build_zip_sync, metas, token)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")
    headers = {
        "Content-Disposition": f'attachment; filename="DriveDesk-{stamp}.zip"',
        "Content-Length": str(size),
    }
    return stream_response(_iter_file(tmp), media_type="application/zip", headers=headers)


# ---------------------------------------------------------------------------
# Resumable upload proxy
# ---------------------------------------------------------------------------

def _safe_upload_url(value: Any) -> str:
    if not isinstance(value, str):
        raise AppError(502, "drive_error", "Google returned an invalid upload session.")
    parsed = urllib.parse.urlparse(value)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not (host == "googleapis.com" or host.endswith(".googleapis.com")):
        raise AppError(502, "drive_error", "Google returned an invalid upload session.")
    return value


def _upload_payload(request: Request, upload_id: str) -> dict[str, Any]:
    if not UPLOAD_ID_RE.fullmatch(upload_id):
        raise AppError(400, "bad_upload", "Invalid upload id.")
    token = request.cookies.get(UPLOAD_COOKIE_PREFIX + upload_id)
    payload = verify_token(token)
    if not payload or payload.get("kind") != "upload" or payload.get("sub") != APP_USERNAME:
        raise AppError(410, "upload_expired", "This upload session has expired. Start the upload again.")
    _safe_upload_url(payload.get("u"))
    return payload


@app.post("/api/uploads/init")
async def api_upload_init(request: Request):
    session = require_session(request)
    require_csrf(request, session)
    data = await read_json(request)
    parent_id = data.get("parent_id") or await get_root_id()
    parent_id = validate_file_id(parent_id)
    await assert_in_root(parent_id, allow_root=True, expected_folder=True)
    name = sanitize_name(data.get("name"))
    mime = sanitize_mime(data.get("mime_type"))
    size = data.get("size")
    if isinstance(size, bool) or not isinstance(size, int) or size < 0 or size > MAX_UPLOAD_BYTES:
        raise AppError(413, "upload_too_large", "That file is too large or has an invalid size.")
    folder_id = parent_id
    for segment in parse_relative_path(data.get("relative_path"), name):
        folder_id = await get_or_create_folder(folder_id, segment)
    if size == 0:
        created = await google_json("POST", "/files", params={"fields": FILE_META_FIELDS, "supportsAllDrives": "true"}, body={
            "name": name, "mimeType": mime, "parents": [folder_id],
        })
        _invalidate_telemetry()
        return json_response({"done": True, "item": map_item(created)}, status=201)
    metadata = {"name": name, "mimeType": mime, "parents": [folder_id]}
    upload_url = f"{UPLOAD_API}/files?uploadType=resumable&supportsAllDrives=true&fields={urllib.parse.quote(FILE_META_FIELDS, safe='')}"
    status, response_headers, raw = await google_request(
        "POST", upload_url,
        {
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": mime,
            "X-Upload-Content-Length": str(size),
            "Accept": "application/json",
        },
        json.dumps(metadata, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
        60,
    )
    if status not in (200, 201):
        _raise_google_error(status, raw)
    location = _safe_upload_url(response_headers.get("location"))
    upload_id = secrets.token_urlsafe(18)
    token = issue_token({
        "kind": "upload", "u": location, "s": size, "n": name, "f": folder_id, "sub": APP_USERNAME,
    }, UPLOAD_TTL)
    response = json_response({"done": False, "upload_id": upload_id, "chunk_size": CHUNK_SIZE, "total": size})
    set_upload_cookie(response, upload_id, token)
    return response


@app.put("/api/uploads/{upload_id}/chunk")
async def api_upload_chunk(request: Request):
    session = require_session(request)
    require_csrf(request, session)
    upload_id = request.path_params.get("upload_id") or ""
    payload = _upload_payload(request, upload_id)
    body = await read_body_limited(request, CHUNK_SIZE + 1024)
    content_range = request.headers.get("content-range") or ""
    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", content_range)
    if not match:
        raise AppError(400, "bad_range", "A valid Content-Range header is required.")
    start, end, total = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    expected_total = int(payload.get("s") or 0)
    if total != expected_total or start < 0 or end < start or end >= total or end - start + 1 != len(body):
        raise AppError(400, "bad_range", "The upload chunk does not match the declared size.")
    status, response_headers, raw = await google_request(
        "PUT", str(payload.get("u")),
        {
            "Content-Type": "application/octet-stream",
            "Content-Length": str(len(body)),
            "Content-Range": content_range,
            "Accept": "application/json",
        },
        body,
        120,
    )
    if status in (200, 201):
        try:
            created = json.loads(raw.decode("utf-8"))
        except Exception:
            created = {}
        response = json_response({"done": True, "item": map_item(created)}, status=201)
        clear_upload_cookie(response, upload_id)
        _invalidate_telemetry()
        return response
    if status == 308:
        received = 0
        range_header = response_headers.get("range") or ""
        range_match = re.fullmatch(r"bytes=0-(\d+)", range_header)
        if range_match:
            received = int(range_match.group(1)) + 1
        return json_response({"done": False, "received": received, "total": total})
    if status in (404, 410):
        response = json_response({"error": {"code": "upload_expired", "message": "This upload session expired. Start again."}}, status=410)
        clear_upload_cookie(response, upload_id)
        return response
    _raise_google_error(status, raw)


@app.delete("/api/uploads/{upload_id}")
async def api_upload_cancel(request: Request):
    session = require_session(request)
    require_csrf(request, session)
    upload_id = request.path_params.get("upload_id") or ""
    payload = _upload_payload(request, upload_id)
    try:
        await google_request("DELETE", str(payload.get("u")), {"Content-Length": "0"}, None, 20)
    except Exception:
        pass
    response = json_response({"ok": True})
    clear_upload_cookie(response, upload_id)
    return response


# ---------------------------------------------------------------------------
# Security headers and error handling
# ---------------------------------------------------------------------------

def _inline_hash(text: str) -> str:
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return "'sha256-" + base64.b64encode(digest).decode("ascii") + "'"


def _content_security_policy() -> str:
    script_hashes: list[str] = []
    style_hashes: list[str] = []
    try:
        html = INDEX_PATH.read_text(encoding="utf-8")
        for match in re.finditer(r"<script(?:\s[^>]*)?>(.*?)</script>", html, re.DOTALL | re.IGNORECASE):
            if match.group(1).strip():
                script_hashes.append(_inline_hash(match.group(1)))
        for match in re.finditer(r"<style(?:\s[^>]*)?>(.*?)</style>", html, re.DOTALL | re.IGNORECASE):
            if match.group(1).strip():
                style_hashes.append(_inline_hash(match.group(1)))
    except OSError:
        pass
    script_src = " ".join(["'self'"] + script_hashes)
    style_src = " ".join(["'self'"] + style_hashes)
    directives = [
        "default-src 'self'",
        "base-uri 'none'",
        "object-src 'none'",
        "frame-ancestors 'none'",
        "form-action 'self'",
        "img-src 'self' data: blob:",
        "media-src 'self' blob:",
        "connect-src 'self'",
        "font-src 'self'",
        f"style-src {style_src}",
        f"script-src {script_src}",
        "worker-src 'none'",
        "manifest-src 'self'",
        "require-trusted-types-for 'script'",
        "trusted-types 'none'",
    ]
    return "; ".join(directives)


def security_headers(path: str) -> dict[str, str]:
    headers = {
        "Content-Security-Policy": _content_security_policy(),
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=(), interest-cohort=()",
        "Cross-Origin-Opener-Policy": "same-origin",
        "Cross-Origin-Resource-Policy": "same-origin",
        "X-Permitted-Cross-Domain-Policies": "none",
        "X-Robots-Tag": "noindex, nofollow",
        "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    }
    if path.startswith("/api/github/"):
        headers["Cross-Origin-Resource-Policy"] = "cross-origin"
    if path.startswith("/api/") or path in {"/", "/index.html"}:
        headers["Cache-Control"] = "no-store"
    return headers


def add_security_headers(response: Any, path: str) -> None:
    for key, value in security_headers(path).items():
        if FASTAPI_AVAILABLE:
            response.headers[key] = value
        else:
            response.headers = [(k, v) for k, v in response.headers if k.lower() != key.lower()]
            response.headers.append((key, value))


@app.get("/api/health")
async def api_health(request: Request):
    return json_response({"ok": True, "status": "healthy", "fastapi": FASTAPI_AVAILABLE})


@app.get("/api/github/stats")
async def api_github_stats(request: Request):
    return json_response(await _build_github_stats(), headers=_cors_headers(request))


@app.options("/api/github/stats")
async def api_github_stats_preflight(request: Request):
    return empty_response(204, headers=_cors_headers(request))


if FASTAPI_AVAILABLE:
    @app.middleware("http")
    async def security_middleware(request: Request, call_next):
        try:
            response = await call_next(request)
        except AppError as exc:
            response = json_response({"error": {"code": exc.code, "message": exc.message}}, status=exc.status, headers=exc.headers)
        except Exception:
            log.exception("unhandled request error")
            response = json_response({"error": {"code": "internal_error", "message": "The server could not complete that request."}}, status=500)
        add_security_headers(response, request.url.path)
        return response

    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError):
        return json_response({"error": {"code": exc.code, "message": exc.message}}, status=exc.status, headers=exc.headers)

    @app.exception_handler(Exception)
    async def generic_error_handler(request: Request, exc: Exception):
        log.exception("unhandled application error")
        return json_response({"error": {"code": "internal_error", "message": "The server could not complete that request."}}, status=500)
