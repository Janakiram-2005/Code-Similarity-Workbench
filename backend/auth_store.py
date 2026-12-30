"""Google Sign-In verification, Admin passcode unlock, single team session lock, allowlist/quota, and 5-day history storage."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

import google.auth
import requests
from dotenv import load_dotenv
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import id_token as google_id_token
from google.oauth2 import service_account

BACKEND_DIR = Path(__file__).resolve().parent
DATA_DIR = BACKEND_DIR / "data"
LOCAL_ALLOWLIST_PATH = DATA_DIR / "allowlist.json"
LOCAL_HISTORY_PATH = DATA_DIR / "history.json"

SESSION_COOKIE_NAME = "plagremover_session"
ADMIN_COOKIE_NAME = "plagremover_admin"
SESSION_TTL_SECONDS = 7 * 24 * 3600
ADMIN_SESSION_TTL_SECONDS = 12 * 3600
HISTORY_TTL_SECONDS = 5 * 24 * 3600
MAX_HISTORY_PER_USER = 50
DEFAULT_TEAM_SESSION_TTL_SECONDS = 20 * 60
TEAM_SESSION_TOUCH_INTERVAL_SECONDS = 90
CLOUD_SCOPE = "https://www.googleapis.com/auth/cloud-platform"

_STORE_LOCK = threading.Lock()
_HISTORY_LOCK = threading.Lock()
_CREDS_LOCK = threading.Lock()
_CACHED_GCP_CREDS: Any = None
_EPHEMERAL_SECRET = secrets.token_hex(32)


class AuthError(Exception):
    """Base authentication/authorization failure."""


class AccessDeniedError(AuthError):
    """Raised when a signed-in user is not on the approved friends allowlist."""

    def __init__(self, message: str, email: str = "", can_request: bool = False, status: str = "unapproved") -> None:
        super().__init__(message)
        self.email = email
        self.can_request = can_request
        self.status = status


class TeamSessionConflictError(AuthError):
    """Raised when another non-admin team session is already active."""

    def __init__(
        self,
        message: str,
        active_email: str = "",
        started_at: str = "",
        expires_at: str = "",
        remaining_seconds: int = 0,
    ) -> None:
        super().__init__(message)
        self.active_email = active_email
        self.started_at = started_at
        self.expires_at = expires_at
        self.remaining_seconds = remaining_seconds


class AdminPasscodeError(AuthError):
    """Raised when an incorrect admin passcode is entered."""


class AdminPasscodeNotConfiguredError(AuthError):
    """Raised when ADMIN_PASSCODE is missing on the server."""


class QuotaExceededError(AuthError):
    """Raised when a friend exceeds their daily request quota."""


class AllowlistStoreError(Exception):
    """Raised when reading or writing persistent JSON/GCS state fails."""


def get_auth_config() -> dict[str, Any]:
    """Read auth, admin passcode, team-lock timeout, and persistence settings."""
    load_dotenv(BACKEND_DIR / ".env", override=False)
    admin_email = (os.getenv("ADMIN_EMAIL") or "").strip().lower()
    admin_passcode = (os.getenv("ADMIN_PASSCODE") or "").strip()
    google_client_id = (os.getenv("GOOGLE_CLIENT_ID") or "").strip()
    session_secret = (os.getenv("SESSION_SECRET") or "").strip() or _EPHEMERAL_SECRET
    gcs_bucket = (os.getenv("ALLOWLIST_GCS_BUCKET") or "").strip()
    gcs_object = (os.getenv("ALLOWLIST_GCS_OBJECT") or "plagremover/allowlist.json").strip()
    history_gcs_object = (os.getenv("HISTORY_GCS_OBJECT") or "plagremover/history.json").strip()

    try:
        default_quota = max(1, int(os.getenv("DEFAULT_DAILY_QUOTA") or "25"))
    except ValueError:
        default_quota = 25

    try:
        team_session_ttl = max(60, min(86400, int(os.getenv("TEAM_SESSION_TIMEOUT_SECONDS") or str(DEFAULT_TEAM_SESSION_TTL_SECONDS))))
    except ValueError:
        team_session_ttl = DEFAULT_TEAM_SESSION_TTL_SECONDS

    return {
        "admin_email": admin_email,
        "admin_passcode": admin_passcode,
        "google_client_id": google_client_id,
        "session_secret": session_secret,
        "gcs_bucket": gcs_bucket,
        "gcs_object": gcs_object,
        "history_gcs_object": history_gcs_object,
        "default_quota": default_quota,
        "team_session_ttl": team_session_ttl,
        "is_cloud_run": bool(os.getenv("K_SERVICE")),
    }


def _today_utc() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")


def _now_ts() -> float:
    return time.time()


def _ts_to_iso(ts: float | None = None) -> str:
    target = dt.datetime.fromtimestamp(ts if ts is not None else _now_ts(), tz=dt.timezone.utc)
    return target.replace(microsecond=0).isoformat()


def _now_iso() -> str:
    return _ts_to_iso()


def _empty_store() -> dict[str, Any]:
    return {"friends": {}, "pending_requests": {}, "team_session": None}


def _empty_history_store() -> dict[str, Any]:
    return {"entries": []}


def _get_gcp_access_token() -> str:
    """Obtain and cache a GCP OAuth bearer token via vertex-api-key.json or Cloud Run ADC."""
    global _CACHED_GCP_CREDS
    with _CREDS_LOCK:
        if _CACHED_GCP_CREDS is not None and getattr(_CACHED_GCP_CREDS, "valid", False):
            return str(_CACHED_GCP_CREDS.token)

        key_path = BACKEND_DIR / "vertex-api-key.json"
        if not key_path.is_file():
            secret_path = Path("/etc/secrets/vertex-api-key.json")
            if secret_path.is_file():
                key_path = secret_path

        if key_path.is_file():
            creds = service_account.Credentials.from_service_account_file(
                str(key_path),
                scopes=[CLOUD_SCOPE],
            )
        else:
            raw_env_json = (os.getenv("VERTEX_SERVICE_ACCOUNT_JSON") or "").strip()
            if raw_env_json:
                info = json.loads(raw_env_json if raw_env_json.startswith("{") else base64.b64decode(raw_env_json).decode("utf-8"))
                creds = service_account.Credentials.from_service_account_info(info, scopes=[CLOUD_SCOPE])
            else:
                creds, _ = google.auth.default(scopes=[CLOUD_SCOPE])

        creds.refresh(GoogleAuthRequest())
        _CACHED_GCP_CREDS = creds
        return str(creds.token)


def _read_json_store(
    local_path: Path,
    gcs_object: str,
    default_factory: Callable[[], dict[str, Any]],
    store_label: str,
) -> dict[str, Any]:
    """Read a JSON document from GCS (when configured) or local disk."""
    cfg = get_auth_config()
    if cfg["gcs_bucket"]:
        try:
            token = _get_gcp_access_token()
            obj_encoded = quote(gcs_object, safe="")
            url = f"https://storage.googleapis.com/storage/v1/b/{cfg['gcs_bucket']}/o/{obj_encoded}?alt=media"
            resp = requests.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=10)
            if resp.status_code == 404:
                return default_factory()
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            raise AllowlistStoreError(
                f"Failed to read {store_label} from GCS bucket '{cfg['gcs_bucket']}': {exc}"
            ) from exc
    else:
        if not local_path.is_file():
            return default_factory()
        try:
            data = json.loads(local_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise AllowlistStoreError(f"Failed to read local {store_label} JSON: {exc}") from exc

    if not isinstance(data, dict):
        return default_factory()
    defaults = default_factory()
    for key, val in defaults.items():
        data.setdefault(key, val)
    return data


def _write_json_store(
    local_path: Path,
    gcs_object: str,
    data: dict[str, Any],
    store_label: str,
) -> None:
    """Persist a JSON document to GCS (when configured) or local disk."""
    cfg = get_auth_config()
    payload = json.dumps(data, indent=2)
    if cfg["gcs_bucket"]:
        try:
            token = _get_gcp_access_token()
            obj_encoded = quote(gcs_object, safe="")
            url = f"https://storage.googleapis.com/upload/storage/v1/b/{cfg['gcs_bucket']}/o?uploadType=media&name={obj_encoded}"
            resp = requests.post(
                url,
                data=payload.encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                timeout=10,
            )
            resp.raise_for_status()
        except Exception as exc:
            raise AllowlistStoreError(
                f"Failed to write {store_label} to GCS bucket '{cfg['gcs_bucket']}': {exc}"
            ) from exc
    else:
        try:
            local_path.parent.mkdir(parents=True, exist_ok=True)
            local_path.write_text(payload, encoding="utf-8")
        except OSError as exc:
            raise AllowlistStoreError(f"Failed to write local {store_label} JSON: {exc}") from exc


def _read_store_unlocked() -> dict[str, Any]:
    cfg = get_auth_config()
    return _read_json_store(LOCAL_ALLOWLIST_PATH, cfg["gcs_object"], _empty_store, "allowlist")


def _write_store_unlocked(data: dict[str, Any]) -> None:
    cfg = get_auth_config()
    _write_json_store(LOCAL_ALLOWLIST_PATH, cfg["gcs_object"], data, "allowlist")


def _read_history_unlocked() -> dict[str, Any]:
    cfg = get_auth_config()
    return _read_json_store(LOCAL_HISTORY_PATH, cfg["history_gcs_object"], _empty_history_store, "history")


def _write_history_unlocked(data: dict[str, Any]) -> None:
    cfg = get_auth_config()
    _write_json_store(LOCAL_HISTORY_PATH, cfg["history_gcs_object"], data, "history")


def _mask_email(email: str) -> str:
    if "@" not in email:
        return email
    local, domain = email.split("@", 1)
    if len(local) <= 2:
        masked_local = local[0] + "*"
    else:
        masked_local = local[:2] + "***" + local[-1]
    return f"{masked_local}@{domain}"


def _active_team_session_unlocked(store: dict[str, Any], now_ts: float | None = None) -> tuple[dict[str, Any] | None, bool]:
    """Return (active_lock_or_None, expired_and_cleared)."""
    lock = store.get("team_session")
    if not isinstance(lock, dict) or not lock.get("session_id"):
        if lock is not None:
            store["team_session"] = None
            return None, True
        return None, False

    now_val = _now_ts() if now_ts is None else now_ts
    expires_ts = float(lock.get("expires_at_ts") or 0)
    if expires_ts <= now_val:
        store["team_session"] = None
        return None, True
    return lock, False


def _format_team_session_summary(lock: dict[str, Any] | None, now_ts: float | None = None) -> dict[str, Any]:
    if not isinstance(lock, dict) or not lock.get("session_id"):
        return {"active": False}
    now_val = _now_ts() if now_ts is None else now_ts
    expires_ts = float(lock.get("expires_at_ts") or 0)
    remaining = max(0, int(expires_ts - now_val))
    if remaining <= 0:
        return {"active": False}
    return {
        "active": True,
        "email": lock.get("email") or "",
        "name": lock.get("name") or "",
        "started_at": lock.get("started_at") or "",
        "last_seen_at": lock.get("last_seen_at") or "",
        "expires_at": lock.get("expires_at") or "",
        "remaining_seconds": remaining,
    }


def verify_google_token(token_str: str) -> dict[str, Any]:
    """Cryptographically verify a Google Sign-In ID token and return profile claims."""
    cfg = get_auth_config()
    client_id = cfg["google_client_id"]
    if not client_id:
        raise AuthError("GOOGLE_CLIENT_ID is not configured on the server.")
    if not token_str or not isinstance(token_str, str):
        raise AuthError("Missing Google ID token.")

    try:
        info = google_id_token.verify_oauth2_token(
            token_str.strip(),
            GoogleAuthRequest(),
            client_id,
        )
    except Exception as exc:
        raise AuthError(f"Invalid or expired Google sign-in token: {exc}") from exc

    email = str(info.get("email") or "").strip().lower()
    if not email or not info.get("email_verified"):
        raise AuthError("Google account email must be verified.")

    return {
        "email": email,
        "name": str(info.get("name") or email.split("@")[0]).strip(),
        "picture": str(info.get("picture") or "").strip(),
    }


def _sign_payload(raw_b64: str, secret: str) -> str:
    sig = hmac.new(secret.encode("utf-8"), raw_b64.encode("ascii"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")


def _create_signed_token(body: dict[str, Any]) -> str:
    cfg = get_auth_config()
    raw_b64 = base64.urlsafe_b64encode(json.dumps(body).encode("utf-8")).decode("ascii").rstrip("=")
    sig = _sign_payload(raw_b64, cfg["session_secret"])
    return f"{raw_b64}.{sig}"


def _parse_signed_token(cookie_val: str | None) -> dict[str, Any] | None:
    if not cookie_val or "." not in cookie_val:
        return None
    raw_b64, sig = cookie_val.split(".", 1)
    cfg = get_auth_config()
    expected = _sign_payload(raw_b64, cfg["session_secret"])
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        padded = raw_b64 + "=" * (-len(raw_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception:
        return None
    if int(payload.get("exp", 0)) < int(_now_ts()):
        return None
    return payload


def create_session_token(user: dict[str, Any]) -> str:
    """Create an HMAC-signed user session cookie payload."""
    body: dict[str, Any] = {
        "email": user["email"],
        "name": user.get("name", ""),
        "picture": user.get("picture", ""),
        "role": user.get("role", "friend"),
        "exp": int(_now_ts()) + SESSION_TTL_SECONDS,
    }
    if user.get("session_id"):
        body["sid"] = user["session_id"]
    return _create_signed_token(body)


def parse_session_token(cookie_val: str | None) -> dict[str, Any] | None:
    """Validate an HMAC-signed session cookie and return claims or None."""
    return _parse_signed_token(cookie_val)


def create_admin_unlock_token(email: str) -> str:
    """Create an HMAC-signed Admin Panel passcode unlock token bound to admin email."""
    return _create_signed_token(
        {
            "email": email.strip().lower(),
            "role": "admin",
            "scope": "admin_unlock",
            "exp": int(_now_ts()) + ADMIN_SESSION_TTL_SECONDS,
        }
    )


def verify_admin_passcode(passcode: str, admin_email: str) -> str:
    """Validate the .env ADMIN_PASSCODE in constant time and issue an unlock token."""
    cfg = get_auth_config()
    expected = cfg["admin_passcode"]
    if not expected:
        raise AdminPasscodeNotConfiguredError(
            "ADMIN_PASSCODE is not configured on the server (.env / Cloud Run env)."
        )
    supplied = str(passcode or "").strip()
    if not supplied or not hmac.compare_digest(supplied, expected):
        raise AdminPasscodeError("Invalid admin passcode.")
    return create_admin_unlock_token(admin_email)


def is_admin_unlocked(user: dict[str, Any] | None, admin_cookie_val: str | None) -> bool:
    """Require both Admin Google/identity role and a valid passcode-unlocked admin cookie."""
    if not user or user.get("role") != "admin":
        return False
    claims = _parse_signed_token(admin_cookie_val)
    if not claims or claims.get("scope") != "admin_unlock" or claims.get("role") != "admin":
        return False
    return str(claims.get("email") or "").strip().lower() == str(user.get("email") or "").strip().lower()


def authorize_user_profile(
    profile: dict[str, Any],
    existing_session_cookie: str | None = None,
) -> dict[str, Any]:
    """Verify allowlist access and acquire the single active team session (admin exempt)."""
    cfg = get_auth_config()
    email = profile["email"].strip().lower()
    if email == cfg["admin_email"]:
        return {
            "email": email,
            "name": profile.get("name") or "Admin",
            "picture": profile.get("picture") or "",
            "role": "admin",
        }

    existing_claims = parse_session_token(existing_session_cookie)
    existing_sid = (
        str(existing_claims.get("sid") or "")
        if existing_claims and str(existing_claims.get("email") or "").strip().lower() == email
        else ""
    )

    now_val = _now_ts()
    with _STORE_LOCK:
        store = _read_store_unlocked()
        friend = store["friends"].get(email)
        if not friend:
            pending = email in store["pending_requests"]
            raise AccessDeniedError(
                f"{email} is not approved yet. Ask the admin to grant access.",
                email=email,
                can_request=not pending,
                status="pending" if pending else "unapproved",
            )
        if friend.get("status") != "active":
            raise AccessDeniedError(
                f"Access for {email} is currently paused by the admin.",
                email=email,
                can_request=False,
                status="paused",
            )

        active_lock, _ = _active_team_session_unlocked(store, now_val)
        if active_lock and active_lock.get("session_id") != existing_sid:
            active_email = str(active_lock.get("email") or "")
            remaining_sec = max(1, int(float(active_lock.get("expires_at_ts") or now_val) - now_val))
            mins = max(1, (remaining_sec + 59) // 60)
            raise TeamSessionConflictError(
                f"A team session is already active ({_mask_email(active_email)}). Only one rewriter session is allowed at a time; wait ~{mins}m, ask them to Sign Out, or ask Admin to release it.",
                active_email=_mask_email(active_email),
                started_at=str(active_lock.get("started_at") or ""),
                expires_at=str(active_lock.get("expires_at") or ""),
                remaining_seconds=remaining_sec,
            )

        sid = active_lock["session_id"] if (active_lock and existing_sid) else secrets.token_hex(16)
        expires_ts = now_val + cfg["team_session_ttl"]
        store["team_session"] = {
            "email": email,
            "name": friend.get("name") or profile.get("name") or email.split("@")[0],
            "session_id": sid,
            "started_at": (active_lock or {}).get("started_at") or _ts_to_iso(now_val),
            "last_seen_at": _ts_to_iso(now_val),
            "last_seen_ts": now_val,
            "expires_at": _ts_to_iso(expires_ts),
            "expires_at_ts": expires_ts,
        }

        friend["last_login_at"] = _ts_to_iso(now_val)
        if profile.get("name"):
            friend["name"] = friend.get("name") or profile["name"]
        if profile.get("picture"):
            friend["picture"] = profile["picture"]
        _write_store_unlocked(store)

    today = _today_utc()
    used_today = int(friend.get("used_today") or 0) if friend.get("usage_date") == today else 0
    return {
        "email": email,
        "name": friend.get("name") or profile.get("name") or email,
        "picture": profile.get("picture") or friend.get("picture") or "",
        "role": "friend",
        "session_id": sid,
        "daily_limit": int(friend.get("daily_limit") or cfg["default_quota"]),
        "used_today": used_today,
        "session_expires_at": _ts_to_iso(expires_ts),
    }


def resolve_current_user(cookie_val: str | None) -> dict[str, Any] | None:
    """Resolve and re-validate current session user against allowlist and single team lock."""
    claims = parse_session_token(cookie_val)
    if not claims:
        return None
    email = str(claims.get("email") or "").strip().lower()
    cfg = get_auth_config()
    if email == cfg["admin_email"]:
        return {
            "email": email,
            "name": claims.get("name") or "Admin",
            "picture": claims.get("picture") or "",
            "role": "admin",
        }

    sid = str(claims.get("sid") or "").strip()
    if not sid:
        return None

    now_val = _now_ts()
    with _STORE_LOCK:
        store = _read_store_unlocked()
        active_lock, expired_cleared = _active_team_session_unlocked(store, now_val)
        friend = store["friends"].get(email)
        if not friend or friend.get("status") != "active":
            if active_lock and active_lock.get("email") == email:
                store["team_session"] = None
                expired_cleared = True
            if expired_cleared:
                _write_store_unlocked(store)
            return None

        if not active_lock or active_lock.get("session_id") != sid or active_lock.get("email") != email:
            if expired_cleared:
                _write_store_unlocked(store)
            return None

        last_seen_ts = float(active_lock.get("last_seen_ts") or 0)
        if now_val - last_seen_ts >= TEAM_SESSION_TOUCH_INTERVAL_SECONDS:
            new_exp = now_val + cfg["team_session_ttl"]
            active_lock["last_seen_at"] = _ts_to_iso(now_val)
            active_lock["last_seen_ts"] = now_val
            active_lock["expires_at"] = _ts_to_iso(new_exp)
            active_lock["expires_at_ts"] = new_exp
            _write_store_unlocked(store)

        today = _today_utc()
        used_today = int(friend.get("used_today") or 0) if friend.get("usage_date") == today else 0
        return {
            "email": email,
            "name": friend.get("name") or claims.get("name") or email,
            "picture": claims.get("picture") or friend.get("picture") or "",
            "role": "friend",
            "session_id": sid,
            "daily_limit": int(friend.get("daily_limit") or cfg["default_quota"]),
            "used_today": used_today,
            "session_expires_at": active_lock.get("expires_at") or "",
        }


def release_team_session(cookie_val: str | None = None, force: bool = False) -> bool:
    """Release the single active team session lock (on sign out or admin force-end)."""
    claims = parse_session_token(cookie_val) if cookie_val else None
    sid = str((claims or {}).get("sid") or "")
    email = str((claims or {}).get("email") or "").strip().lower()

    with _STORE_LOCK:
        store = _read_store_unlocked()
        lock = store.get("team_session")
        if not lock:
            return False
        if force or (sid and lock.get("session_id") == sid and lock.get("email") == email):
            store["team_session"] = None
            _write_store_unlocked(store)
            return True
    return False


def heartbeat_team_session(cookie_val: str | None) -> dict[str, Any]:
    """Extend the current friend's team session lock while their tab stays open."""
    user = resolve_current_user(cookie_val)
    if not user:
        return {"active": False}
    if user.get("role") == "admin":
        return {"active": True, "role": "admin"}

    cfg = get_auth_config()
    now_val = _now_ts()
    with _STORE_LOCK:
        store = _read_store_unlocked()
        active_lock, _ = _active_team_session_unlocked(store, now_val)
        if not active_lock or active_lock.get("session_id") != user.get("session_id"):
            return {"active": False}
        if now_val - float(active_lock.get("last_seen_ts") or 0) >= 30:
            new_exp = now_val + cfg["team_session_ttl"]
            active_lock["last_seen_at"] = _ts_to_iso(now_val)
            active_lock["last_seen_ts"] = now_val
            active_lock["expires_at"] = _ts_to_iso(new_exp)
            active_lock["expires_at_ts"] = new_exp
            _write_store_unlocked(store)
        return _format_team_session_summary(active_lock, now_val)


def submit_access_request(profile: dict[str, Any], note: str = "") -> dict[str, Any]:
    """Record a pending friend access request for admin review."""
    email = profile["email"].strip().lower()
    with _STORE_LOCK:
        store = _read_store_unlocked()
        if email in store["friends"]:
            return {"status": store["friends"][email].get("status", "active")}
        store["pending_requests"][email] = {
            "email": email,
            "name": profile.get("name") or email.split("@")[0],
            "picture": profile.get("picture") or "",
            "note": note.strip()[:200],
            "requested_at": _now_iso(),
        }
        _write_store_unlocked(store)
    return {"status": "pending"}


def consume_user_quota(email: str) -> None:
    """Increment and enforce per-friend daily request limit (admin is unlimited)."""
    cfg = get_auth_config()
    norm_email = email.strip().lower()
    if (cfg["admin_email"] and norm_email == cfg["admin_email"]) or norm_email == "local-admin@localhost":
        return

    with _STORE_LOCK:
        store = _read_store_unlocked()
        friend = store["friends"].get(norm_email)
        if not friend or friend.get("status") != "active":
            raise AccessDeniedError("Access revoked or paused by admin.", email=norm_email)

        today = _today_utc()
        if friend.get("usage_date") != today:
            friend["usage_date"] = today
            friend["used_today"] = 0

        limit = int(friend.get("daily_limit") or cfg["default_quota"])
        used = int(friend.get("used_today") or 0)
        if used >= limit:
            raise QuotaExceededError(
                f"Daily limit reached ({used}/{limit} runs today). Ask the admin to raise your limit."
            )

        friend["used_today"] = used + 1
        friend["total_runs"] = int(friend.get("total_runs") or 0) + 1
        friend["last_used_at"] = _now_iso()
        _write_store_unlocked(store)


def list_admin_state() -> dict[str, Any]:
    """Return allowlisted friends, pending requests, team session lock status, and usage stats."""
    cfg = get_auth_config()
    today = _today_utc()
    now_val = _now_ts()
    with _STORE_LOCK:
        store = _read_store_unlocked()
        active_lock, expired_cleared = _active_team_session_unlocked(store, now_val)
        if expired_cleared:
            _write_store_unlocked(store)

        friends = []
        total_today = 0
        for email, entry in sorted(store["friends"].items()):
            used_today = int(entry.get("used_today") or 0) if entry.get("usage_date") == today else 0
            total_today += used_today
            friends.append(
                {
                    "email": email,
                    "name": entry.get("name") or email.split("@")[0],
                    "picture": entry.get("picture") or "",
                    "status": entry.get("status") or "active",
                    "daily_limit": int(entry.get("daily_limit") or cfg["default_quota"]),
                    "used_today": used_today,
                    "total_runs": int(entry.get("total_runs") or 0),
                    "added_at": entry.get("added_at") or "",
                    "last_used_at": entry.get("last_used_at") or "",
                }
            )
        pending = sorted(
            store["pending_requests"].values(),
            key=lambda x: x.get("requested_at", ""),
            reverse=True,
        )
        team_session = _format_team_session_summary(active_lock, now_val)

    return {
        "admin_email": cfg["admin_email"],
        "storage_mode": "gcs" if cfg["gcs_bucket"] else "local_json",
        "team_session_timeout_minutes": max(1, cfg["team_session_ttl"] // 60),
        "team_session": team_session,
        "friends": friends,
        "pending_requests": pending,
        "stats": {
            "total_friends": len(friends),
            "active_friends": sum(1 for f in friends if f["status"] == "active"),
            "pending_count": len(pending),
            "runs_today": total_today,
        },
    }


def upsert_friend(email: str, name: str = "", daily_limit: int | None = None) -> dict[str, Any]:
    """Add or approve a friend's Gmail and remove any matching pending request."""
    norm_email = email.strip().lower()
    if "@" not in norm_email or "." not in norm_email.split("@")[-1]:
        raise ValueError("Please enter a valid email address.")
    cfg = get_auth_config()
    if cfg["admin_email"] and norm_email == cfg["admin_email"]:
        raise ValueError("Admin email already has permanent full access.")

    limit = max(1, min(1000, int(daily_limit or cfg["default_quota"])))
    with _STORE_LOCK:
        store = _read_store_unlocked()
        pending_entry = store["pending_requests"].pop(norm_email, None) or {}
        existing = store["friends"].get(norm_email) or {}
        store["friends"][norm_email] = {
            "email": norm_email,
            "name": (name or "").strip() or existing.get("name") or pending_entry.get("name") or norm_email.split("@")[0],
            "picture": existing.get("picture") or pending_entry.get("picture") or "",
            "status": "active",
            "daily_limit": limit,
            "usage_date": existing.get("usage_date") or _today_utc(),
            "used_today": int(existing.get("used_today") or 0),
            "total_runs": int(existing.get("total_runs") or 0),
            "added_at": existing.get("added_at") or _now_iso(),
            "last_used_at": existing.get("last_used_at") or "",
        }
        _write_store_unlocked(store)
    return store["friends"][norm_email]


def update_friend(email: str, status: str | None = None, daily_limit: int | None = None, name: str | None = None) -> dict[str, Any]:
    """Toggle a friend's active/paused status or update their daily quota."""
    norm_email = email.strip().lower()
    with _STORE_LOCK:
        store = _read_store_unlocked()
        friend = store["friends"].get(norm_email)
        if not friend:
            raise KeyError(f"Friend '{norm_email}' not found.")
        if status is not None:
            if status not in ("active", "paused"):
                raise ValueError("status must be 'active' or 'paused'.")
            friend["status"] = status
            if status == "paused":
                lock = store.get("team_session")
                if isinstance(lock, dict) and lock.get("email") == norm_email:
                    store["team_session"] = None
        if daily_limit is not None:
            friend["daily_limit"] = max(1, min(1000, int(daily_limit)))
        if name is not None and name.strip():
            friend["name"] = name.strip()
        _write_store_unlocked(store)
    return friend


def delete_friend(email: str) -> bool:
    """Remove a friend from the allowlist and clear their active lock if held."""
    norm_email = email.strip().lower()
    with _STORE_LOCK:
        store = _read_store_unlocked()
        existed = norm_email in store["friends"]
        store["friends"].pop(norm_email, None)
        lock = store.get("team_session")
        if isinstance(lock, dict) and lock.get("email") == norm_email:
            store["team_session"] = None
            existed = True
        if existed:
            _write_store_unlocked(store)
        return existed


def dismiss_pending_request(email: str) -> bool:
    """Remove a pending access request."""
    norm_email = email.strip().lower()
    with _STORE_LOCK:
        store = _read_store_unlocked()
        existed = norm_email in store["pending_requests"]
        store["pending_requests"].pop(norm_email, None)
        if existed:
            _write_store_unlocked(store)
        return existed


# ---------------------------------------------------------------------------
# Per-User Code History with Automatic 5-Day Expiry Cleanup
# ---------------------------------------------------------------------------

def _prune_expired_history_unlocked(hist: dict[str, Any], now_val: float | None = None) -> int:
    """Remove all history records past their 5-day expiry timestamp; return count removed."""
    entries = hist.get("entries")
    if not isinstance(entries, list):
        hist["entries"] = []
        return 0
    cutoff = _now_ts() if now_val is None else now_val
    kept = []
    removed = 0
    for item in entries:
        if not isinstance(item, dict):
            removed += 1
            continue
        exp_ts = float(item.get("expires_ts") or 0)
        if exp_ts > cutoff:
            kept.append(item)
        else:
            removed += 1
    hist["entries"] = kept
    return removed


def prune_expired_history() -> int:
    """Purge all expired (>5 day) history records on disk / GCS."""
    with _HISTORY_LOCK:
        hist = _read_history_unlocked()
        removed = _prune_expired_history_unlocked(hist)
        if removed:
            _write_history_unlocked(hist)
        return removed


def _derive_history_title(entry_data: dict[str, Any]) -> str:
    explicit = str(entry_data.get("title") or "").strip()
    if explicit:
        return explicit[:90]
    problem = str(entry_data.get("problem_statement") or "").strip()
    if problem:
        first_line = next((ln.strip() for ln in problem.splitlines() if ln.strip()), "")
        if first_line:
            return first_line[:90]
    code_src = str(entry_data.get("original_code") or entry_data.get("clean_code") or "").strip()
    for ln in code_src.splitlines():
        s = ln.strip()
        if s and not s.startswith(("#include", "import ", "from ", "//", "/*", "*")):
            return s[:80]
    lang = str(entry_data.get("language") or "Code").strip()
    mode = str(entry_data.get("mode") or "run").strip()
    return f"{lang} {mode}"


def list_user_history(email: str) -> list[dict[str, Any]]:
    """Return unexpired 5-day saved code history owned strictly by `email`."""
    norm_email = email.strip().lower()
    now_val = _now_ts()
    with _HISTORY_LOCK:
        hist = _read_history_unlocked()
        removed = _prune_expired_history_unlocked(hist, now_val)
        if removed:
            _write_history_unlocked(hist)

        items = [
            dict(item)
            for item in hist["entries"]
            if str(item.get("owner_email") or "").strip().lower() == norm_email
        ]

    items.sort(key=lambda x: float(x.get("created_ts") or 0), reverse=True)
    for item in items:
        item["expires_in_seconds"] = max(0, int(float(item.get("expires_ts") or now_val) - now_val))
    return items


def add_user_history(email: str, entry_data: dict[str, Any]) -> dict[str, Any]:
    """Save or update a per-user code history item with automatic 5-day expiration."""
    norm_email = email.strip().lower()
    now_val = _now_ts()
    expires_val = now_val + HISTORY_TTL_SECONDS

    mode = str(entry_data.get("mode") or "audit").strip()
    language = str(entry_data.get("language") or "C++").strip()
    model = str(entry_data.get("model") or "").strip()
    thinking_level = str(entry_data.get("thinking_level") or "LOW").strip().upper()
    problem_statement = str(entry_data.get("problem_statement") or "")[:15000]
    original_code = str(entry_data.get("original_code") or "")[:40000]
    clean_code = str(entry_data.get("clean_code") or "")[:40000]

    new_item: dict[str, Any] = {
        "id": secrets.token_hex(8),
        "owner_email": norm_email,
        "mode": mode,
        "title": _derive_history_title(entry_data),
        "language": language,
        "model": model,
        "thinking_level": thinking_level,
        "problem_statement": problem_statement,
        "original_code": original_code,
        "clean_code": clean_code,
        "original_score": entry_data.get("original_score"),
        "clean_score": entry_data.get("clean_score"),
        "threshold": entry_data.get("threshold"),
        "passed": entry_data.get("passed"),
        "why_it_changed": [str(x)[:300] for x in (entry_data.get("why_it_changed") or [])[:4]],
        "created_at": _ts_to_iso(now_val),
        "created_ts": now_val,
        "expires_at": _ts_to_iso(expires_val),
        "expires_ts": expires_val,
    }

    with _HISTORY_LOCK:
        hist = _read_history_unlocked()
        _prune_expired_history_unlocked(hist, now_val)

        # Avoid cluttering history if identical code/mode/clean output saved within 60s
        kept_entries: list[dict[str, Any]] = []
        for existing in hist["entries"]:
            same_owner = str(existing.get("owner_email") or "").strip().lower() == norm_email
            recent_dup = (
                same_owner
                and abs(now_val - float(existing.get("created_ts") or 0)) <= 60
                and existing.get("mode") == mode
                and existing.get("language") == language
                and existing.get("original_code") == original_code
                and existing.get("clean_code") == clean_code
            )
            if not recent_dup:
                kept_entries.append(existing)

        kept_entries.append(new_item)

        # Keep up to MAX_HISTORY_PER_USER newest items per user without trimming other users
        own_items = sorted(
            (e for e in kept_entries if str(e.get("owner_email") or "").lower() == norm_email),
            key=lambda x: float(x.get("created_ts") or 0),
            reverse=True,
        )[:MAX_HISTORY_PER_USER]
        own_ids = {e["id"] for e in own_items}
        hist["entries"] = [
            e
            for e in kept_entries
            if str(e.get("owner_email") or "").lower() != norm_email or e["id"] in own_ids
        ]
        _write_history_unlocked(hist)

    out = dict(new_item)
    out["expires_in_seconds"] = HISTORY_TTL_SECONDS
    return out


def delete_user_history(email: str, entry_id: str) -> bool:
    """Delete a single history entry only if owned by `email`."""
    norm_email = email.strip().lower()
    target_id = str(entry_id or "").strip()
    if not target_id:
        return False

    now_val = _now_ts()
    with _HISTORY_LOCK:
        hist = _read_history_unlocked()
        removed_expired = _prune_expired_history_unlocked(hist, now_val)
        before_len = len(hist["entries"])
        hist["entries"] = [
            item
            for item in hist["entries"]
            if not (
                item.get("id") == target_id
                and str(item.get("owner_email") or "").strip().lower() == norm_email
            )
        ]
        deleted = len(hist["entries"]) < before_len
        if deleted or removed_expired:
            _write_history_unlocked(hist)
        return deleted
