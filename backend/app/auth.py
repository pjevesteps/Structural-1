from __future__ import annotations

from collections import deque
from contextvars import ContextVar
import getpass
import hashlib
import hmac
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sys
import threading
import time
from typing import Optional
from urllib.parse import urlsplit

from fastapi import HTTPException, Request, Response

logger = logging.getLogger(__name__)

SESSION_COOKIE_NAME = "sao_session"
SESSION_TTL_SECONDS = 7 * 24 * 3600  # 7 days
USERNAME_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
MIN_PRODUCTION_SECRET_LENGTH = 32
SCRYPT_PREFIX = "scrypt$"
_WEAK_SECRET_PLACEHOLDERS = {
    "secret",
    "changeme",
    "change-me",
    "change_me",
    "dev",
    "test",
    "password",
    "default",
    "example",
    "placeholder",
    "123456",
}
DEFAULT_CORS_ORIGINS = (
    "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8000,http://127.0.0.1:8000"
)

current_user: ContextVar[Optional[str]] = ContextVar("sao_current_user", default=None)

_FALLBACK_SECRET: Optional[str] = None
_FALLBACK_WARNED = False
_LOGIN_RATE_LOCK = threading.Lock()
_LOGIN_FAILURES: dict[str, deque[float]] = {}
# Single-process lock; multi-worker deployments are intentionally unsupported
# because file/in-memory revocation and storage locks are process-local
# (single-worker uvicorn is enforced in Dockerfile).
_REVOCATION_LOCK = threading.RLock()
_REVOCATION_CACHE: dict[Path, tuple[tuple[int, int, int, int], dict[str, int]]] = {}
_PENDING_REVOCATIONS: dict[Path, dict[str, int]] = {}


def is_valid_username(username: str | None) -> bool:
    return isinstance(username, str) and bool(USERNAME_RE.fullmatch(username))


def normalize_username(raw: str | None) -> str:
    return (raw or "").strip().lower()


def is_auth_enabled() -> bool:
    return os.getenv("AUTH_ENABLED", "").strip().lower() in ("true", "1", "yes")


def is_production_env() -> bool:
    app_env = os.getenv("APP_ENV", "").strip().lower()
    if app_env in ("production", "prod"):
        return True
    if os.getenv("RAILWAY_ENVIRONMENT", "").strip():
        return True
    if os.getenv("RAILWAY_ENVIRONMENT_NAME", "").strip():
        return True
    return False


def is_hashed_passwords_required() -> bool:
    raw = os.getenv("AUTH_REQUIRE_HASHED_PASSWORDS", "").strip().lower()
    if raw in ("false", "0", "no"):
        return False
    if raw in ("true", "1", "yes"):
        return True
    return is_production_env()


def is_hashed_password(stored: str | None) -> bool:
    return isinstance(stored, str) and stored.startswith(SCRYPT_PREFIX)


def hash_password(
    password: str,
    *,
    salt_hex: Optional[str] = None,
    n: int = 16384,
    r: int = 8,
    p: int = 1,
) -> str:
    """Hash a plaintext password with stdlib scrypt into 'scrypt$N$r$p$salt_hex$dk_hex'."""
    if not isinstance(password, str) or not password:
        raise ValueError("Password must be a non-empty string.")
    salt = bytes.fromhex(salt_hex) if salt_hex is not None else secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        maxmem=64 * 1024 * 1024,
    )
    return f"scrypt${n}${r}${p}${salt.hex()}${dk.hex()}"


def verify_password(stored: str, candidate: str) -> bool:
    """Verify candidate password against an scrypt$ hash (or legacy plaintext with constant-time compare)."""
    if not stored:
        return False
    if is_hashed_password(stored):
        parts = stored.split("$")
        if len(parts) != 6:
            return False
        _, n_str, r_str, p_str, salt_hex, dk_hex = parts
        try:
            n_val, r_val, p_val = int(n_str), int(r_str), int(p_str)
            if n_val < 1024 or (n_val & (n_val - 1)) != 0 or r_val < 1 or p_val < 1:
                return False
            salt = bytes.fromhex(salt_hex)
            expected_dk = bytes.fromhex(dk_hex)
            cand_dk = hashlib.scrypt(
                (candidate or "").encode("utf-8"),
                salt=salt,
                n=n_val,
                r=r_val,
                p=p_val,
                dklen=len(expected_dk),
                maxmem=64 * 1024 * 1024,
            )
            return hmac.compare_digest(expected_dk, cand_dk)
        except (ValueError, TypeError):
            return False
    return hmac.compare_digest(stored, candidate or "")


def get_revoked_users() -> set[str]:
    """Parse comma-separated revoked usernames from AUTH_REVOKED_USERS."""
    raw = os.getenv("AUTH_REVOKED_USERS", "")
    revoked: set[str] = set()
    for item in raw.split(","):
        norm = normalize_username(item)
        if norm and is_valid_username(norm):
            revoked.add(norm)
    return revoked


def validate_production_auth_config() -> None:
    """Fail closed at startup when running in production or strict hashed-password mode."""
    if is_auth_enabled():
        plaintext_users = [u for u, pw in get_beta_users().items() if not is_hashed_password(pw)]
        if plaintext_users:
            if is_hashed_passwords_required():
                raise RuntimeError(
                    "Startup blocked: AUTH_REQUIRE_HASHED_PASSWORDS=true is set, but BETA_USERS "
                    f"contains plaintext credentials for {len(plaintext_users)} account(s). "
                    "Migrate entries using 'python -m backend.app.auth hash-password'."
                )
            if is_production_env():
                logger.warning(
                    "SECURITY WARNING: BETA_USERS contains plaintext passwords in production for %d account(s). "
                    "Migrate hashes via 'python -m backend.app.auth hash-password' and set AUTH_REQUIRE_HASHED_PASSWORDS=true.",
                    len(plaintext_users),
                )

    if not is_production_env():
        return
    if not is_auth_enabled():
        raise RuntimeError(
            "Production startup blocked: AUTH_ENABLED must be set to 'true' when running in "
            "APP_ENV=production or Railway."
        )
    env_secret = os.getenv("AUTH_SECRET", "").strip()
    if (
        not env_secret
        or len(env_secret) < MIN_PRODUCTION_SECRET_LENGTH
        or env_secret.lower() in _WEAK_SECRET_PLACEHOLDERS
        or len(set(env_secret)) < 8
    ):
        raise RuntimeError(
            f"Production startup blocked: AUTH_SECRET must be set to a strong persistent secret "
            f"(at least {MIN_PRODUCTION_SECRET_LENGTH} characters with non-trivial entropy)."
        )


def get_auth_secret() -> bytes:
    global _FALLBACK_SECRET, _FALLBACK_WARNED
    env_secret = os.getenv("AUTH_SECRET", "").strip()
    if env_secret:
        return env_secret.encode("utf-8")
    if _FALLBACK_SECRET is None:
        _FALLBACK_SECRET = secrets.token_hex(32)
    if not _FALLBACK_WARNED:
        logger.warning(
            "AUTH_ENABLED is true but AUTH_SECRET is unset; using an ephemeral process-level secret. "
            "Set AUTH_SECRET in Railway variables so sessions persist across restarts."
        )
        _FALLBACK_WARNED = True
    return _FALLBACK_SECRET.encode("utf-8")


VALID_ROLES = ("viewer", "engineer", "admin")


def get_user_roles() -> dict[str, str]:
    """Parse comma-separated username:role pairs from AUTH_ROLES (viewer|engineer|admin)."""
    raw = os.getenv("AUTH_ROLES", "")
    roles: dict[str, str] = {}
    for entry in raw.split(","):
        item = entry.strip()
        if not item or ":" not in item:
            continue
        raw_user, raw_role = item.split(":", 1)
        username = normalize_username(raw_user)
        role = raw_role.strip().lower()
        if is_valid_username(username) and role in VALID_ROLES:
            roles[username] = role
    return roles


def get_role_for_user(username: str | None) -> str:
    norm = normalize_username(username)
    if norm:
        mapped = get_user_roles().get(norm)
        if mapped:
            return mapped
    return "viewer" if is_auth_enabled() else "engineer"


def get_current_role() -> str:
    return get_role_for_user(current_user.get())


def require_roles(*allowed: str) -> str:
    """Enforce Role-Based Access Control (RBAC) for privileged engineering actions."""
    role = get_current_role()
    if role not in allowed:
        raise HTTPException(
            status_code=403,
            detail=(
                f"Insufficient permissions: role '{role}' cannot perform this action. "
                f"Required role: {', '.join(allowed)}."
            ),
        )
    return role


def get_beta_users() -> dict[str, str]:
    """Parse comma-separated username:password pairs from BETA_USERS."""
    raw = os.getenv("BETA_USERS", "")
    users: dict[str, str] = {}
    for entry in raw.split(","):
        item = entry.strip()
        if not item or ":" not in item:
            continue
        raw_user, raw_pass = item.split(":", 1)
        username = normalize_username(raw_user)
        password = raw_pass.strip()
        if not is_valid_username(username) or not password:
            continue
        users[username] = password
    return users


def get_bot_api_credentials() -> tuple[str, str]:
    key = os.getenv("BOT_API_KEY", "").strip()
    bot_user = normalize_username(os.getenv("BOT_API_USER", "paul")) or "paul"
    if not is_valid_username(bot_user):
        bot_user = "paul"
    return key, bot_user


def verify_credentials(username: str, password: str) -> Optional[str]:
    norm_user = normalize_username(username)
    if not is_valid_username(norm_user):
        return None
    if norm_user in get_revoked_users():
        return None
    users = get_beta_users()
    expected = users.get(norm_user)
    if expected is None:
        return None
    if verify_password(expected, password or ""):
        return norm_user
    return None


def _revocation_store_path() -> Path:
    from . import storage  # lazy import avoids auth <-> storage circular dependency

    return storage.get_data_dir() / "revoked_tokens.json"


def _prune_revoked_jtis(entries: dict[str, int], now: float) -> dict[str, int]:
    active: dict[str, int] = {}
    for jti, exp in entries.items():
        if isinstance(jti, str) and jti and type(exp) is int and exp > now:
            active[jti] = exp
    return active


class _RevocationStoreError(OSError):
    """Raised when an existing revocation store cannot be read or parsed on cold start."""


def _stat_signature(st: os.stat_result) -> tuple[int, int, int, int]:
    return (st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino)


def _merge_pending_revocations(
    cache_key: Path,
    base: dict[str, int],
    now: float,
) -> dict[str, int]:
    raw_pending = _PENDING_REVOCATIONS.get(cache_key)
    if not raw_pending:
        return base
    active_pending = _prune_revoked_jtis(raw_pending, now)
    if active_pending:
        if len(active_pending) != len(raw_pending):
            _PENDING_REVOCATIONS[cache_key] = active_pending
        merged = dict(base)
        merged.update(active_pending)
        return merged
    _PENDING_REVOCATIONS.pop(cache_key, None)
    return base


def _load_revoked_jtis(now: float) -> dict[str, int]:
    path = _revocation_store_path()
    cache_key = path.resolve()
    cached = _REVOCATION_CACHE.get(cache_key)
    try:
        st = path.stat()
    except FileNotFoundError:
        _REVOCATION_CACHE.pop(cache_key, None)
        return _merge_pending_revocations(cache_key, {}, now)
    except OSError as exc:
        logger.error("Failed to stat token revocation store %s: %s", path, exc)
        if cached is not None:
            return _merge_pending_revocations(cache_key, _prune_revoked_jtis(cached[1], now), now)
        raise _RevocationStoreError(f"Failed to stat token revocation store {path}") from exc

    stat_sig = _stat_signature(st)
    if cached is not None and cached[0] == stat_sig:
        return _merge_pending_revocations(cache_key, _prune_revoked_jtis(cached[1], now), now)

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        _REVOCATION_CACHE.pop(cache_key, None)
        return _merge_pending_revocations(cache_key, {}, now)
    except (OSError, ValueError) as exc:
        logger.error("Failed to read token revocation store %s: %s", path, exc)
        if cached is not None:
            return _merge_pending_revocations(cache_key, _prune_revoked_jtis(cached[1], now), now)
        raise _RevocationStoreError(f"Failed to read token revocation store {path}") from exc

    if not isinstance(raw, dict):
        logger.error("Token revocation store %s did not contain a JSON object", path)
        if cached is not None:
            return _merge_pending_revocations(cache_key, _prune_revoked_jtis(cached[1], now), now)
        raise _RevocationStoreError(f"Token revocation store {path} did not contain a JSON object")

    active = _prune_revoked_jtis(raw, now)
    _REVOCATION_CACHE[cache_key] = (stat_sig, dict(active))
    return _merge_pending_revocations(cache_key, active, now)


def _save_revoked_jtis(entries: dict[str, int]) -> None:
    from . import storage  # lazy import avoids auth <-> storage circular dependency

    path = _revocation_store_path()
    cache_key = path.resolve()
    snapshot = dict(entries)
    # Record pending revocations separately so fail-closed protection holds if disk persistence
    # fails, without pinning the cached disk snapshot's stat_sig to None.
    pending = dict(_PENDING_REVOCATIONS.get(cache_key, {}))
    pending.update(snapshot)
    _PENDING_REVOCATIONS[cache_key] = pending
    storage.atomic_write_text(
        path,
        json.dumps(snapshot, sort_keys=True),
        prefix=".revoked_",
    )
    try:
        st = path.stat()
    except OSError:
        pass
    else:
        _REVOCATION_CACHE[cache_key] = (_stat_signature(st), snapshot)
        _PENDING_REVOCATIONS.pop(cache_key, None)


def create_session_token(
    username: str,
    ttl_seconds: int = SESSION_TTL_SECONDS,
    now: Optional[float] = None,
) -> str:
    norm_user = normalize_username(username)
    if not is_valid_username(norm_user):
        raise ValueError("Invalid username for session token.")
    ts = now if now is not None else time.time()
    exp = int(ts + ttl_seconds)
    jti = secrets.token_hex(16)
    payload = f"{norm_user}|{exp}|{jti}"
    sig = hmac.new(get_auth_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}|{sig}"


def _parse_and_verify_token_parts(
    token: Optional[str],
    now: Optional[float] = None,
) -> Optional[tuple[str, int, str]]:
    if not token or not isinstance(token, str):
        return None
    parts = token.split("|")
    if len(parts) != 4:
        return None
    username, exp_str, jti, sig = parts
    if not is_valid_username(username):
        return None
    if not jti or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", jti):
        return None
    try:
        exp = int(exp_str)
    except ValueError:
        return None
    ts = now if now is not None else time.time()
    if exp <= ts:
        return None
    payload = f"{username}|{exp_str}|{jti}"
    expected_sig = hmac.new(get_auth_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected_sig, sig):
        return None
    return username, exp, jti


def verify_session_token(token: Optional[str], now: Optional[float] = None) -> Optional[str]:
    ts = now if now is not None else time.time()
    parsed = _parse_and_verify_token_parts(token, now=ts)
    if parsed is None:
        return None
    username, _exp, jti = parsed
    with _REVOCATION_LOCK:
        try:
            revoked = _load_revoked_jtis(ts)
        except _RevocationStoreError:
            return None
        if jti in revoked:
            return None
    return username


def revoke_session_token(token: Optional[str], now: Optional[float] = None) -> bool:
    ts = now if now is not None else time.time()
    parsed = _parse_and_verify_token_parts(token, now=ts)
    if parsed is None:
        return False
    _username, exp, jti = parsed
    with _REVOCATION_LOCK:
        cache_key = _revocation_store_path().resolve()
        try:
            entries = _load_revoked_jtis(ts)
        except _RevocationStoreError:
            pending = _prune_revoked_jtis(_PENDING_REVOCATIONS.get(cache_key, {}), ts)
            pending[jti] = exp
            _PENDING_REVOCATIONS[cache_key] = pending
            raise
        entries[jti] = exp
        _save_revoked_jtis(entries)
    return True


def authenticate_request_with_method(request: Request) -> tuple[Optional[str], Optional[str]]:
    revoked = get_revoked_users()
    # 1. Optional machine-to-machine API key (e.g. my-bots-room Building AI Agent)
    bot_key, bot_user = get_bot_api_credentials()
    header_key = (request.headers.get("x-api-key") or "").strip()
    if bot_key and header_key and hmac.compare_digest(bot_key, header_key):
        if bot_user in revoked:
            return None, None
        return bot_user, "api_key"

    # 2. Signed HttpOnly session cookie
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    cookie_user = verify_session_token(cookie_token)
    if cookie_user and cookie_user not in revoked and cookie_user in get_beta_users():
        return cookie_user, "cookie"
    return None, None


def authenticate_request(request: Request) -> Optional[str]:
    user, _ = authenticate_request_with_method(request)
    return user


def _normalize_origin(raw: str) -> Optional[str]:
    text = (raw or "").strip()
    if not text or text.lower() == "null":
        return None
    parsed = urlsplit(text)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https") or not parsed.netloc:
        return None
    hostname = (parsed.hostname or "").lower()
    if not hostname:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    host_fmt = f"[{hostname}]" if ":" in hostname else hostname
    if port is None or (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        return f"{scheme}://{host_fmt}"
    return f"{scheme}://{host_fmt}:{port}"


_DEFAULT_TRUSTED_PROXY_NETS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
)


def _is_trusted_proxy(request: Request) -> bool:
    """Return True only when the immediate peer IP is a trusted reverse proxy."""
    peer = (request.client.host if request.client and request.client.host else "").strip()
    if not peer:
        return False
    extra = [x.strip() for x in os.getenv("TRUSTED_PROXY_IPS", "").split(",") if x.strip()]
    if "*" in extra or peer in extra:
        return True
    try:
        peer_ip = ipaddress.ip_address(peer)
    except ValueError:
        return False
    for net in _DEFAULT_TRUSTED_PROXY_NETS:
        if peer_ip in net:
            return True
    for item in extra:
        try:
            if "/" in item and peer_ip in ipaddress.ip_network(item, strict=False):
                return True
        except ValueError:
            continue
    return False


def get_allowed_origins(request: Request) -> set[str]:
    allowed: set[str] = set()

    # Effective origin of the request itself (honor reverse proxy headers only from trusted proxies)
    trusted_proxy = _is_trusted_proxy(request)
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower() if trusted_proxy else ""
    scheme = forwarded_proto if forwarded_proto in ("http", "https") else (request.url.scheme or "http").lower()
    forwarded_host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip() if trusted_proxy else ""
    host = forwarded_host or (request.headers.get("host") or "").strip() or (request.url.netloc or "")
    if host:
        self_origin = _normalize_origin(f"{scheme}://{host}")
        if self_origin:
            allowed.add(self_origin)

    raw_cors = os.getenv("CORS_ORIGINS", DEFAULT_CORS_ORIGINS).strip()
    if raw_cors and raw_cors != "*":
        for item in raw_cors.split(","):
            norm = _normalize_origin(item)
            if norm:
                allowed.add(norm)

    return allowed


def validate_csrf_origin(request: Request) -> tuple[bool, str]:
    sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if sec_fetch_site == "cross-site":
        return False, "Cross-site cookie mutation rejected by CSRF policy."

    allowed = get_allowed_origins(request)
    origin_hdr = request.headers.get("origin")
    if origin_hdr is not None:
        norm_origin = _normalize_origin(origin_hdr)
        if not norm_origin or norm_origin not in allowed:
            return False, "Untrusted Origin header rejected by CSRF policy."
        return True, ""

    referer_hdr = request.headers.get("referer")
    if referer_hdr is not None:
        norm_ref = _normalize_origin(referer_hdr)
        if not norm_ref or norm_ref not in allowed:
            return False, "Untrusted Referer header rejected by CSRF policy."
        return True, ""

    if sec_fetch_site in ("same-origin", "same-site"):
        return True, ""

    return False, "Missing Origin/Referer header rejected by CSRF policy."


def _rate_limit_settings() -> tuple[int, int]:
    try:
        max_attempts = max(1, int(os.getenv("LOGIN_RATE_LIMIT_MAX", "5")))
    except ValueError:
        max_attempts = 5
    try:
        window_sec = max(1, int(os.getenv("LOGIN_RATE_LIMIT_WINDOW_SEC", "60")))
    except ValueError:
        window_sec = 60
    return max_attempts, window_sec


def _user_rate_limit_max() -> int:
    try:
        return max(1, int(os.getenv("LOGIN_USER_RATE_LIMIT_MAX", "15")))
    except ValueError:
        return 15


def get_client_ip(request: Request) -> str:
    if _is_trusted_proxy(request):
        xff = (request.headers.get("x-forwarded-for") or "").strip()
        if xff:
            parts = [p.strip() for p in xff.split(",") if p.strip()]
            if parts:
                return parts[-1]
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _check_bucket_locked(key: str, max_attempts: int, window_sec: int, ts: float, cutoff: float) -> int:
    dq = _LOGIN_FAILURES.get(key)
    if not dq:
        return 0
    while dq and dq[0] <= cutoff:
        dq.popleft()
    if not dq:
        _LOGIN_FAILURES.pop(key, None)
        return 0
    if len(dq) >= max_attempts:
        return max(1, int(dq[0] + window_sec - ts + 0.999))
    return 0


def check_login_rate_limit(
    client_ip: str,
    now: Optional[float] = None,
    username: Optional[str] = None,
) -> tuple[bool, int]:
    max_attempts, window_sec = _rate_limit_settings()
    ts = now if now is not None else time.monotonic()
    cutoff = ts - window_sec
    with _LOGIN_RATE_LOCK:
        retry_after = _check_bucket_locked(f"ip:{client_ip}", max_attempts, window_sec, ts, cutoff)
        norm_user = normalize_username(username)
        if norm_user:
            user_retry = _check_bucket_locked(
                f"user:{norm_user}", _user_rate_limit_max(), window_sec, ts, cutoff
            )
            retry_after = max(retry_after, user_retry)
        if retry_after > 0:
            return False, retry_after
        return True, 0


def _append_failure_bucket_locked(key: str, ts: float, cutoff: float) -> None:
    if len(_LOGIN_FAILURES) > 10000:
        stale_keys = [k for k, v in _LOGIN_FAILURES.items() if not v or v[-1] <= cutoff]
        for k in stale_keys:
            _LOGIN_FAILURES.pop(k, None)
        if len(_LOGIN_FAILURES) > 10000:
            _LOGIN_FAILURES.pop(next(iter(_LOGIN_FAILURES)), None)
    dq = _LOGIN_FAILURES.setdefault(key, deque())
    while dq and dq[0] <= cutoff:
        dq.popleft()
    dq.append(ts)


def record_login_failure(
    client_ip: str,
    now: Optional[float] = None,
    username: Optional[str] = None,
) -> None:
    _, window_sec = _rate_limit_settings()
    ts = now if now is not None else time.monotonic()
    cutoff = ts - window_sec
    with _LOGIN_RATE_LOCK:
        _append_failure_bucket_locked(f"ip:{client_ip}", ts, cutoff)
        norm_user = normalize_username(username)
        if norm_user:
            _append_failure_bucket_locked(f"user:{norm_user}", ts, cutoff)


def clear_login_failures(client_ip: str) -> None:
    with _LOGIN_RATE_LOCK:
        _LOGIN_FAILURES.pop(f"ip:{client_ip}", None)


def reset_login_rate_limiter() -> None:
    with _LOGIN_RATE_LOCK:
        _LOGIN_FAILURES.clear()


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) >= 1 and args[0] == "hash-password":
        pw_arg = args[1] if len(args) >= 2 else getpass.getpass("Password to hash: ")
        print(hash_password(pw_arg))
    else:
        print("Usage: python -m backend.app.auth hash-password [password]", file=sys.stderr)
        sys.exit(2)


def is_secure_request(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    if not _is_trusted_proxy(request):
        return False
    forwarded_proto = request.headers.get("x-forwarded-proto", "")
    first_proto = forwarded_proto.split(",")[0].strip().lower()
    return first_proto == "https"


def set_session_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        path="/",
        secure=is_secure_request(request),
    )


def clear_session_cookie(response: Response, request: Request) -> None:
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=is_secure_request(request),
    )
