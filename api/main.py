"""DriveDesk - a single-user Google Drive file manager.

Pure FastAPI app for Vercel. It signs in one user, proxies Google Drive
operations, and serves the bundled single-page UI.

Environment variables:
  APP_USERNAME, APP_PASSWORD_HASH (or APP_PASSWORD_HASH_B64), SESSION_SECRET,
  COOKIE_SECURE, APP_ORIGIN, MAX_UPLOAD_BYTES,
  GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_REFRESH_TOKEN,
  GOOGLE_DRIVE_ROOT_FOLDER_ID, GOOGLE_DRIVE_ROOT_FOLDER_NAME,
  GITHUB_USERNAME, GITHUB_TOKEN.

Security:
  * Google credentials stay server-side; the OAuth scope is drive.file and the
    configured root folder is enforced on every operation.
  * Sessions are signed HttpOnly cookies; mutations require CSRF and a
    same-origin request.
  * Health responses never include password-hash details or secret lengths.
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
from typing import Any, AsyncIterator, Iterator

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("drivedesk")


# ---------------------------------------------------------------------------
# Errors and FastAPI
# ---------------------------------------------------------------------------

class AppError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers or {}


try:
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse, Response, StreamingResponse
except Exception as exc:  # pragma: no cover - surfaces in Vercel runtime logs
    log.error(
        "FastAPI could not be imported (%s). Ensure requirements.txt at the project "
        "root lists fastapi and that dependencies were installed.",
        exc,
    )
    raise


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
APP_PASSWORD_HASH_B64 = (os.environ.get("APP_PASSWORD_HASH_B64") or "").strip()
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
# Google resumable chunks must be a multiple of 256 KiB. Start at 1 MiB and
# let the client grow to 4 MiB while the link is healthy; this is still below
# the request-body ceiling of the serverless platform.
CHUNK_SIZE = 1024 * 1024
MAX_CHUNK_SIZE = 4 * 1024 * 1024
ZIP_MAX_SELECTION = 100
ZIP_MAX_FILES = 2000
ZIP_MAX_DEPTH = 32
ZIP_MAX_BYTES = 250 * 1024 * 1024
SESSION_TTL = 8 * 60 * 60
# Google keeps resumable upload sessions for about a week. Give the signed
# client token a little less so a stale token is renewed before Google drops it.
UPLOAD_TTL = 6 * 24 * 60 * 60
PREFLIGHT_MAX_ITEMS = 5000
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
UPLOAD_TOKEN_HEADER = "x-upload-token"
UPLOAD_APP_PROP = "ddClientId"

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
UPLOAD_CLIENT_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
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


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1].strip()
    return value


def _decode_b64_text(encoded: str) -> str | None:
    encoded = encoded.strip()
    if not encoded:
        return None
    padded = encoded + "=" * (-len(encoded) % 4)
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            return decoder(padded).decode("utf-8").strip()
        except (ValueError, binascii.Error, UnicodeDecodeError):
            continue
    return None


def _resolve_password_hash() -> tuple[str, str]:
    candidates: list[tuple[str, str]] = []
    raw = _unquote(APP_PASSWORD_HASH)
    if raw:
        candidates.append((raw, "APP_PASSWORD_HASH"))
    if APP_PASSWORD_HASH_B64:
        decoded = _decode_b64_text(APP_PASSWORD_HASH_B64)
        if decoded is None:
            return "", "APP_PASSWORD_HASH_B64 (not valid base64)"
        candidates.append((_unquote(decoded), "APP_PASSWORD_HASH_B64"))
    for value, source in candidates:
        if _parse_password_hash(value) is not None:
            return value, source
    if candidates:
        return candidates[0]
    return "", ""


def _diagnose_password_hash(value: str, source: str) -> str:
    if not value:
        return f"{source or 'APP_PASSWORD_HASH'} is empty"
    parts = value.split("$")
    if len(parts) != 6:
        hint = ""
        if len(parts) < 6:
            hint = " - the '$' characters were probably expanded or stripped; use APP_PASSWORD_HASH_B64 instead"
        return f"expected 6 '$'-separated parts but found {len(parts)}{hint}"
    if parts[0] != "scrypt":
        return f"first part is {parts[0]!r}, expected 'scrypt' (the value may be wrapped in quotes)"
    try:
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
    except ValueError:
        return "n, r, and p must be integers"
    if not (2 ** 10 <= n <= 2 ** 20 and 1 <= r <= 32 and 1 <= p <= 16):
        return f"n/r/p out of range ({n}/{r}/{p})"
    try:
        salt = base64.b64decode(parts[4], validate=True)
        digest = base64.b64decode(parts[5], validate=True)
    except (ValueError, binascii.Error):
        return "salt or digest is not valid base64"
    if len(salt) < 8:
        return f"salt is too short ({len(salt)} bytes)"
    if len(digest) < 16:
        return f"digest is too short ({len(digest)} bytes)"
    return "valid"


_PASSWORD_HASH_TEXT, PASSWORD_HASH_SOURCE = _resolve_password_hash()
PASSWORD_HASH_PARSED = _parse_password_hash(_PASSWORD_HASH_TEXT)
PASSWORD_HASH_DIAGNOSIS = _diagnose_password_hash(_PASSWORD_HASH_TEXT, PASSWORD_HASH_SOURCE)
_DUMMY_SALT = b"drivedesk-invalid-login"
try:
    _DUMMY_DIGEST = hashlib.scrypt(b"invalid-password", salt=_DUMMY_SALT, n=16384, r=8, p=1, dklen=32)
except (AttributeError, ValueError, OSError):  # platform without OpenSSL scrypt
    _DUMMY_DIGEST = hashlib.sha256(b"drivedesk-invalid-password").digest()
_DUMMY_HASH = (16384, 8, 1, _DUMMY_SALT, _DUMMY_DIGEST)

CONFIG_ERRORS: list[str] = []
if len(SESSION_SECRET) < 32:
    CONFIG_ERRORS.append("SESSION_SECRET must be at least 32 bytes.")
if PASSWORD_HASH_PARSED is None:
    CONFIG_ERRORS.append(f"APP_PASSWORD_HASH is unusable: {PASSWORD_HASH_DIAGNOSIS}.")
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
    return JSONResponse(data, status_code=status, headers=headers)


def html_response(content: str, status: int = 200) -> Any:
    return Response(content, status_code=status, media_type="text/html; charset=utf-8")


def empty_response(status: int = 204, headers: dict[str, str] | None = None) -> Any:
    return Response(status_code=status, headers=headers)


def stream_response(iterator: Any, status: int = 200, media_type: str = "application/octet-stream", headers: dict[str, str] | None = None) -> Any:
    return StreamingResponse(iterator, status_code=status, media_type=media_type, headers=headers)


def set_auth_cookies(response: Any, session_token: str, csrf: str) -> None:
    response.set_cookie(SESSION_COOKIE, session_token, max_age=SESSION_TTL, path="/", secure=COOKIE_SECURE, httponly=True, samesite="strict")
    response.set_cookie(CSRF_COOKIE, csrf, max_age=SESSION_TTL, path="/", secure=COOKIE_SECURE, httponly=False, samesite="strict")


def clear_auth_cookies(response: Any) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", secure=COOKIE_SECURE, httponly=True, samesite="strict")
    response.delete_cookie(CSRF_COOKIE, path="/", secure=COOKIE_SECURE, httponly=False, samesite="strict")


def new_csrf() -> str:
    return secrets.token_urlsafe(32)


# ---------------------------------------------------------------------------
# App object
# ---------------------------------------------------------------------------

app = FastAPI(title="DriveDesk", docs_url=None, redoc_url=None, openapi_url=None)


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
_folder_locks: dict[tuple[str, str], asyncio.Lock] = {}
_folder_locks_guard = asyncio.Lock()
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
        raise AppError(503, "not_configured", "Google Drive is not configured on the server yet. Missing: " + ", ".join(missing) + ".")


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


async def _list_folders(parent_id: str, name: str) -> list[dict[str, Any]]:
    """Return every matching folder under ``parent_id``, oldest first.

    Google Drive allows several folders with the same name, so callers must
    choose deterministically. Sorting by ``createdTime`` (then id) makes every
    request converge on the same folder instead of flip-flopping between
    duplicates.
    """
    escaped = _escape_query(name)
    query = (
        f"name = '{escaped}' and '{parent_id}' in parents "
        f"and mimeType = '{FOLDER_MIME}' and trashed = false"
    )
    found = await google_json("GET", "/files", params={
        "q": query,
        "fields": "files(id,name,createdTime)",
        "pageSize": "100",
        "orderBy": "createdTime",
        "supportsAllDrives": "true",
    })
    files = [item for item in (found.get("files") or []) if item.get("id")]
    files.sort(key=lambda item: (str(item.get("createdTime") or ""), str(item.get("id") or "")))
    return files


async def _folder_lock(parent_id: str, name: str) -> asyncio.Lock:
    key = (parent_id, name)
    async with _folder_locks_guard:
        lock = _folder_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _folder_locks[key] = lock
        return lock


async def _list_children(parent_id: str) -> list[dict[str, Any]]:
    """Return every live child of ``parent_id``, following all pages."""
    items: list[dict[str, Any]] = []
    page_token: str | None = None
    while True:
        params: dict[str, str] = {
            "q": f"'{parent_id}' in parents and trashed = false",
            "fields": f"nextPageToken,files({FILE_META_FIELDS})",
            "pageSize": "1000",
            "orderBy": "folder,name_natural",
            "supportsAllDrives": "true",
        }
        if page_token:
            params["pageToken"] = page_token
        data = await google_json("GET", "/files", params=params)
        items.extend(data.get("files") or [])
        page_token = data.get("nextPageToken")
        if not page_token:
            break
    return items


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
        files = await _list_folders("root", name)
        if files:
            _root_id = validate_file_id(files[0].get("id"))
            return _root_id
        created = await google_json("POST", "/files", params={"fields": "id,name,mimeType", "supportsAllDrives": "true"}, body={
            "name": name, "mimeType": FOLDER_MIME, "parents": ["root"],
        })
        # Re-list so a concurrent cold start that also created the folder does
        # not make this request disagree with later requests.
        files = await _list_folders("root", name)
        if files:
            _root_id = validate_file_id(files[0].get("id"))
        else:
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
                "backend": "fastapi",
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
    # Serialize the search-then-create for this exact (parent, name) pair.
    # Folder uploads run two files concurrently; without this lock both
    # requests see "no folder yet" and each create one, splitting the files
    # across duplicate folders.
    lock = await _folder_lock(parent_id, name)
    async with lock:
        files = await _list_folders(parent_id, name)
        if files:
            return validate_file_id(files[0].get("id"))
        created = await google_json("POST", "/files", params={"fields": "id,name,mimeType", "supportsAllDrives": "true"}, body={
            "name": name, "mimeType": FOLDER_MIME, "parents": [parent_id],
        })
        # Re-list after creating. If another instance raced us and made a
        # duplicate, converge on the oldest folder so subsequent uploads land
        # in one place.
        files = await _list_folders(parent_id, name)
        if files:
            return validate_file_id(files[0].get("id"))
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
        # Sliding session: a long upload queue can easily outlive one TTL.
        # Renew only while the existing signed session is still valid.
        renewed = issue_token({
            "sub": APP_USERNAME,
            "csrf": csrf,
            "jti": str(payload.get("jti") or secrets.token_urlsafe(12)),
        }, SESSION_TTL)
        response.set_cookie(SESSION_COOKIE, renewed, max_age=SESSION_TTL, path="/", secure=COOKIE_SECURE, httponly=True, samesite="strict")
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
    problems: list[str] = []
    if PASSWORD_HASH_PARSED is None:
        problems.append(f"APP_PASSWORD_HASH is unusable: {PASSWORD_HASH_DIAGNOSIS}")
    if len(SESSION_SECRET) < 32:
        problems.append("SESSION_SECRET must be at least 32 bytes")
    if problems:
        raise AppError(503, "not_configured", "Sign-in is not configured on the server: " + "; ".join(problems) + ".")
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


def _safe_zip_component(name: Any) -> str:
    try:
        return sanitize_name(name)
    except AppError:
        return "item"


def _unique_zip_path(path: str, used: set[str]) -> str:
    """Return ``path``, adding "(2)", "(3)"… before the extension on a clash."""
    candidate = path
    counter = 2
    while candidate.casefold() in used:
        directory, _, name = path.rpartition("/")
        if not name:
            # Directory entry such as "Folder/": rename its last segment.
            parent, _, last = directory.rpartition("/")
            renamed = f"{last or 'folder'} ({counter})"
            candidate = f"{parent}/{renamed}/" if parent else f"{renamed}/"
        else:
            stem, dot, suffix = name.rpartition(".")
            if dot and stem:
                renamed = f"{stem} ({counter}).{suffix}"
            else:
                renamed = f"{name} ({counter})"
            candidate = f"{directory}/{renamed}" if directory else renamed
        counter += 1
    used.add(candidate.casefold())
    return candidate


def _zip_size(meta: dict[str, Any]) -> int:
    try:
        value = int(meta.get("size") or 0)
    except (TypeError, ValueError):
        return 0
    return value if value > 0 else 0


def _add_zip_file(
    arcname: str,
    meta: dict[str, Any],
    entries: list[tuple[str, dict[str, Any] | None]],
    used: set[str],
    state: dict[str, int],
) -> None:
    if state["files"] >= ZIP_MAX_FILES:
        raise AppError(
            413, "zip_too_large",
            f"A single ZIP can contain at most {ZIP_MAX_FILES} files. Download it in smaller parts.",
        )
    state["bytes"] += _zip_size(meta)
    if state["bytes"] > ZIP_MAX_BYTES:
        raise AppError(
            413, "zip_too_large",
            "The selection is larger than 250 MB for one ZIP. Download it in smaller parts.",
        )
    state["files"] += 1
    entries.append((_unique_zip_path(arcname, used), meta))


async def _walk_zip_folder(
    folder_id: str,
    *,
    base: str,
    label: str,
    depth: int,
    entries: list[tuple[str, dict[str, Any] | None]],
    used: set[str],
    state: dict[str, int],
) -> None:
    """Recursively collect a folder's files, preserving their relative paths.

    ``base`` is the archive path prefix for the folder's contents. A selected
    single folder passes ``""`` so its contents sit at the ZIP root; a folder
    inside a multi-selection passes ``"FolderName/"``.
    """
    if depth > ZIP_MAX_DEPTH:
        raise AppError(413, "zip_too_deep", "A folder is nested too deeply for one ZIP.")
    children = await _list_children(folder_id)
    if not children:
        directory = (base or label).rstrip("/") + "/"
        entries.append((_unique_zip_path(directory, used), None))
        return
    for child in children:
        child_id = str(child.get("id") or "")
        if not child_id:
            continue
        name = _safe_zip_component(child.get("name") or "item")
        path = base + name
        if str(child.get("mimeType") or "") == FOLDER_MIME:
            await _walk_zip_folder(
                child_id, base=path + "/", label=name, depth=depth + 1,
                entries=entries, used=used, state=state,
            )
        elif _downloadable(child):
            _add_zip_file(path, child, entries, used, state)
        else:
            # Google Docs/Sheets/Slides and shortcuts have no raw bytes.
            state["skipped"] += 1


def _build_zip_sync(entries: list[tuple[str, dict[str, Any] | None]], token: str) -> Any:
    tmp = tempfile.TemporaryFile()
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
            for arcname, meta in entries:
                if meta is None:
                    info = zipfile.ZipInfo(arcname)
                    info.create_system = 3
                    info.external_attr = (0o40755 << 16) | 0x10
                    info.compress_type = zipfile.ZIP_STORED
                    archive.writestr(info, b"")
                    continue
                file_id = str(meta.get("id") or "")
                url = f"{DRIVE_API}/files/{urllib.parse.quote(file_id, safe='')}?alt=media&supportsAllDrives=true"
                request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "*/*"})
                try:
                    with urllib.request.urlopen(request, timeout=120) as response:
                        with archive.open(arcname, "w") as target:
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
    if not isinstance(ids, list) or not ids or len(ids) > ZIP_MAX_SELECTION:
        raise AppError(400, "bad_ids", f"Select between 1 and {ZIP_MAX_SELECTION} items.")
    clean_ids = list(dict.fromkeys(validate_file_id(value) for value in ids))
    metas: list[dict[str, Any]] = []
    for file_id in clean_ids:
        # Every selected item must live inside the configured app folder.
        metas.append(await assert_in_root(file_id))

    entries: list[tuple[str, dict[str, Any] | None]] = []
    used: set[str] = set()
    state = {"files": 0, "bytes": 0, "skipped": 0}
    single_folder = len(metas) == 1 and str(metas[0].get("mimeType") or "") == FOLDER_MIME

    for meta in metas:
        name = _safe_zip_component(meta.get("name") or "item")
        if str(meta.get("mimeType") or "") == FOLDER_MIME:
            folder_id = str(meta.get("id") or "")
            await _walk_zip_folder(
                folder_id,
                base="" if single_folder else name + "/",
                label=name,
                depth=1,
                entries=entries,
                used=used,
                state=state,
            )
        elif _downloadable(meta):
            _add_zip_file(name, meta, entries, used, state)
        else:
            state["skipped"] += 1

    if not entries:
        raise AppError(
            400, "empty_zip",
            "The selection is empty or contains only Google Docs and shortcuts, which cannot be downloaded.",
        )

    token = await get_access_token()
    tmp, size = await asyncio.to_thread(_build_zip_sync, entries, token)
    if single_folder:
        filename = f"{_safe_zip_component(metas[0].get('name') or 'folder')}.zip"
    else:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")
        filename = f"DriveDesk-{stamp}.zip"
    headers = {
        "Content-Disposition": _content_disposition("attachment", filename),
        "Content-Length": str(size),
        "X-DriveDesk-Zip-Files": str(state["files"]),
        "X-DriveDesk-Zip-Skipped": str(state["skipped"]),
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


def _received_offset(headers: dict[str, str]) -> int | None:
    raw = headers.get("range") or headers.get("Range") or ""
    match = re.fullmatch(r"bytes=0-(\d+)", raw.strip())
    return int(match.group(1)) + 1 if match else None


def _sanitize_client_id(value: Any) -> str:
    if value is None or value == "":
        return ""
    if not isinstance(value, str) or not UPLOAD_CLIENT_RE.fullmatch(value):
        raise AppError(400, "bad_upload", "Invalid upload client id.")
    return value


async def _find_uploaded_file(client_id: str) -> dict[str, Any] | None:
    """Return a completed file previously created for this client upload id.

    A dropped response can leave Google with a finished file while the browser
    still thinks the upload failed. The app property makes that retry
    idempotent instead of creating a duplicate file.
    """
    if not client_id:
        return None
    try:
        query = (
            f"appProperties has {{ key='{UPLOAD_APP_PROP}' and value='{_escape_query(client_id)}' }}"
            " and trashed = false"
        )
        data = await google_json("GET", "/files", params={
            "q": query,
            "fields": f"files({FILE_META_FIELDS})",
            "pageSize": 1,
            "orderBy": "createdTime",
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        })
        files = data.get("files") if isinstance(data, dict) else None
        if isinstance(files, list) and files:
            return map_item(files[0])
    except Exception:
        log.warning("Could not check for an already-completed upload", exc_info=True)
    return None


async def _recover_completed_upload(payload: dict[str, Any]) -> dict[str, Any] | None:
    return await _find_uploaded_file(str(payload.get("cid") or ""))


def _metadata_size(meta: dict[str, Any]) -> int | None:
    try:
        value = meta.get("size")
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


async def _find_existing_file(parent_id: str, name: str, size: int) -> dict[str, Any] | None:
    """Find an identical live file in one folder (same name and byte size).

    A same-name file with a different size is a changed file, not a duplicate,
    so it is allowed to upload instead of silently losing an update.
    """
    query = (
        f"name = '{_escape_query(name)}' and '{parent_id}' in parents"
        " and trashed = false"
    )
    data = await google_json("GET", "/files", params={
        "q": query,
        "fields": f"files({FILE_META_FIELDS})",
        "pageSize": 20,
        "orderBy": "createdTime",
        "supportsAllDrives": "true",
        "includeItemsFromAllDrives": "true",
    })
    for meta in data.get("files") or []:
        if not isinstance(meta, dict) or meta.get("mimeType") == FOLDER_MIME:
            continue
        if _metadata_size(meta) == size:
            return map_item(meta)
    return None


async def _folder_child_index(folder_id: str, cache: dict[str, tuple[dict[str, str], dict[tuple[str, int], dict[str, Any]]]]):
    if folder_id in cache:
        return cache[folder_id]
    folders: dict[str, str] = {}
    files: dict[tuple[str, int], dict[str, Any]] = {}
    for meta in await _list_children(folder_id):
        if not isinstance(meta, dict):
            continue
        name = str(meta.get("name") or "")
        if not name:
            continue
        if meta.get("mimeType") == FOLDER_MIME:
            try:
                folders.setdefault(name, validate_file_id(meta.get("id")))
            except AppError:
                continue
            continue
        size = _metadata_size(meta)
        if size is None:
            continue
        files.setdefault((name, size), meta)
    index = (folders, files)
    cache[folder_id] = index
    return index


async def _resolve_existing_folder(parent_id: str, segments: list[str], cache: dict[str, Any]) -> str | None:
    current = parent_id
    for segment in segments:
        folders, _ = await _folder_child_index(current, cache)
        next_id = folders.get(segment)
        if not next_id:
            return None
        current = next_id
    return current


def _upload_payload(request: Request, upload_id: str) -> dict[str, Any]:
    if not UPLOAD_ID_RE.fullmatch(upload_id):
        raise AppError(400, "bad_upload", "Invalid upload id.")
    # New clients hold the signed token themselves. The cookie fallback keeps
    # an upload from an old cached page alive during a deploy.
    token = request.headers.get(UPLOAD_TOKEN_HEADER) or request.cookies.get(UPLOAD_COOKIE_PREFIX + upload_id)
    payload = verify_token(token)
    if not payload or payload.get("kind") != "upload" or payload.get("sub") != APP_USERNAME:
        raise AppError(410, "upload_expired", "This upload session has expired. Start the upload again.")
    if payload.get("id") != upload_id:
        raise AppError(410, "upload_expired", "This upload session has expired. Start the upload again.")
    _safe_upload_url(payload.get("u"))
    return payload


@app.post("/api/uploads/preflight")
async def api_upload_preflight(request: Request):
    session = require_session(request)
    require_csrf(request, session)
    # Preflight carries a whole folder batch, so it must not use the default
    # 64 KiB JSON cap. 4 MiB still sits below the serverless request ceiling.
    data = await read_json(request, 4 * 1024 * 1024)
    parent_id = data.get("parent_id") or await get_root_id()
    parent_id = validate_file_id(parent_id)
    await assert_in_root(parent_id, allow_root=True, expected_folder=True)
    items = data.get("items")
    if not isinstance(items, list):
        raise AppError(400, "bad_items", "A list of files is required.")
    if len(items) > PREFLIGHT_MAX_ITEMS:
        raise AppError(400, "too_many_items", f"Check at most {PREFLIGHT_MAX_ITEMS} files at a time.")
    cache: dict[str, Any] = {}
    skips: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        relative_path = item.get("relative_path")
        name = item.get("name")
        if not isinstance(name, str) or not name:
            name = str(relative_path or "").replace("\\", "/").rsplit("/", 1)[-1]
        try:
            name = sanitize_name(name)
            size = item.get("size")
            if isinstance(size, bool) or not isinstance(size, int) or size < 0 or size > MAX_UPLOAD_BYTES:
                continue
            segments = parse_relative_path(relative_path, name)
        except AppError:
            continue
        target = await _resolve_existing_folder(parent_id, segments, cache)
        if target is None:
            continue
        _, files = await _folder_child_index(target, cache)
        existing = files.get((name, size))
        if existing:
            skips.append({"index": index, "item": map_item(existing)})
    return json_response({
        "checked": len(items),
        "skipped": len(skips),
        "skips": skips,
    })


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
    client_id = _sanitize_client_id(data.get("client_id"))
    recover = bool(data.get("recover"))
    size = data.get("size")
    if isinstance(size, bool) or not isinstance(size, int) or size < 0 or size > MAX_UPLOAD_BYTES:
        raise AppError(413, "upload_too_large", "That file is too large or has an invalid size.")
    if recover and client_id:
        existing = await _find_uploaded_file(client_id)
        if existing:
            return json_response({"done": True, "item": existing}, status=201)
    folder_id = parent_id
    for segment in parse_relative_path(data.get("relative_path"), name):
        folder_id = await get_or_create_folder(folder_id, segment)
    skip_existing = data.get("skip_existing", True) is not False
    if skip_existing and not recover:
        existing = await _find_existing_file(folder_id, name, size)
        if existing:
            return json_response({"done": True, "skipped": True, "item": existing}, status=201)
    app_properties = {UPLOAD_APP_PROP: client_id} if client_id else None
    if size == 0:
        body = {"name": name, "mimeType": mime, "parents": [folder_id]}
        if app_properties:
            body["appProperties"] = app_properties
        created = await google_json("POST", "/files", params={"fields": FILE_META_FIELDS, "supportsAllDrives": "true"}, body=body)
        _invalidate_telemetry()
        return json_response({"done": True, "item": map_item(created)}, status=201)
    metadata = {"name": name, "mimeType": mime, "parents": [folder_id]}
    if app_properties:
        metadata["appProperties"] = app_properties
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
        "kind": "upload", "id": upload_id, "u": location, "s": size, "n": name,
        "f": folder_id, "cid": client_id, "sub": APP_USERNAME,
    }, UPLOAD_TTL)
    return json_response({
        "done": False,
        "upload_id": upload_id,
        "upload_token": token,
        "chunk_size": CHUNK_SIZE,
        "max_chunk_size": MAX_CHUNK_SIZE,
        "total": size,
        "expires_in": UPLOAD_TTL,
    })


@app.put("/api/uploads/{upload_id}/chunk")
async def api_upload_chunk(request: Request):
    session = require_session(request)
    require_csrf(request, session)
    upload_id = request.path_params.get("upload_id") or ""
    payload = _upload_payload(request, upload_id)
    body = await read_body_limited(request, MAX_CHUNK_SIZE + 1024)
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
        _invalidate_telemetry()
        return json_response({"done": True, "item": map_item(created)}, status=201)
    if status == 308:
        received = _received_offset(response_headers)
        return json_response({
            "done": False,
            "received": received or 0,
            "known": received is not None,
            "total": total,
        })
    if status in (404, 410):
        existing = await _recover_completed_upload(payload)
        if existing:
            _invalidate_telemetry()
            return json_response({"done": True, "item": existing}, status=201)
        return json_response({"error": {"code": "upload_expired", "message": "This upload session expired. Start again."}}, status=410)
    _raise_google_error(status, raw)


@app.get("/api/uploads/{upload_id}/status")
async def api_upload_status(request: Request):
    """Ask Google how many bytes a resumable session already has.

    This makes a lost chunk response safe: the browser can learn the true
    offset instead of guessing, and a completed-but-unseen file is returned
    so it is not uploaded twice.
    """
    require_session(request)
    upload_id = request.path_params.get("upload_id") or ""
    payload = _upload_payload(request, upload_id)
    total = int(payload.get("s") or 0)
    status, response_headers, raw = await google_request(
        "PUT", str(payload.get("u")),
        {
            "Content-Length": "0",
            "Content-Range": f"bytes */{total}",
            "Accept": "application/json",
        },
        None,
        30,
    )
    if status == 308:
        received = _received_offset(response_headers)
        return json_response({
            "done": False,
            "received": received or 0,
            "known": received is not None,
            "total": total,
        })
    if status in (200, 201):
        try:
            created = json.loads(raw.decode("utf-8"))
        except Exception:
            created = {}
        _invalidate_telemetry()
        return json_response({"done": True, "item": map_item(created)}, status=201)
    if status in (404, 410):
        existing = await _recover_completed_upload(payload)
        if existing:
            _invalidate_telemetry()
            return json_response({"done": True, "item": existing}, status=201)
        return json_response({"error": {"code": "upload_expired", "message": "This upload session expired. Start again."}}, status=410)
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
    return json_response({"ok": True})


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
    except Exception:
        # Never let CSP hash generation take down a request; a missing or
        # non-text index.html simply yields a hash-less policy.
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
        response.headers[key] = value


@app.get("/api/health")
async def api_health(request: Request):
    return json_response({
        "ok": True,
        "status": "healthy",
        "configured": {
            "signin": PASSWORD_HASH_PARSED is not None and len(SESSION_SECRET) >= 32,
            "drive": all((GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_REFRESH_TOKEN)),
        },
    })


@app.get("/api/github/stats")
async def api_github_stats(request: Request):
    return json_response(await _build_github_stats(), headers=_cors_headers(request))


@app.options("/api/github/stats")
async def api_github_stats_preflight(request: Request):
    return empty_response(204, headers=_cors_headers(request))


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    try:
        response = await call_next(request)
    except AppError as exc:
        response = json_response({"error": {"code": exc.code, "message": exc.message}}, status=exc.status, headers=exc.headers)
    except Exception:
        log.exception("unhandled request error")
        response = json_response({"error": {"code": "internal_error", "message": "The server could not complete that request."}}, status=500)
    try:
        add_security_headers(response, request.url.path)
    except Exception:
        log.exception("failed to apply security headers")
    return response


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError):
    return json_response({"error": {"code": exc.code, "message": exc.message}}, status=exc.status, headers=exc.headers)


@app.exception_handler(Exception)
async def generic_error_handler(request: Request, exc: Exception):
    log.exception("unhandled application error")
    return json_response({"error": {"code": "internal_error", "message": "The server could not complete that request."}}, status=500)
