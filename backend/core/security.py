import asyncio
import hashlib
import hmac
import os
import time
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token
from jose import JWTError, jwt
from passlib.context import CryptContext

from .config import settings

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
security_bearer = HTTPBearer()

_EPHEMERAL_FALLBACK: dict[str, tuple[str, float]] = {}
_RATE_FALLBACK: dict[str, list[float]] = {}
_REVOKED_FALLBACK: dict[str, float] = {}


def _prune_dict(store: dict[str, float] | dict[str, tuple[str, float]], now: float) -> None:
    if len(store) <= 5000:
        return
    expired = [k for k, v in store.items() if (v[1] if isinstance(v, tuple) else v) <= now]
    for k in expired:
        store.pop(k, None)


def verify_calendly_webhook(body: bytes, signature_header: str, timestamp_header: str, tolerance_seconds: int = 300) -> bool:
    """Verify Calendly webhook HMAC-SHA256 signature. Never bypasses when signing key is unset."""
    if not settings.calendly_webhook_signing_key:
        return False
    try:
        ts = int(timestamp_header)
        now_ts = int(time.time())
        if abs(now_ts - ts) > tolerance_seconds:
            return False
        payload = f"{ts}.{body.decode('utf-8')}"
        expected = hmac.new(
            settings.calendly_webhook_signing_key.encode("utf-8"),
            payload.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        sig = None
        for part in signature_header.split(","):
            part = part.strip()
            if part.startswith("v1="):
                sig = part[3:]
                break
        if sig is None:
            return False
        return hmac.compare_digest(expected, sig)
    except Exception:
        return False


def verify_pubsub_token(authorization_header: str | None) -> bool:
    """Verify Google OIDC bearer token for Gmail Pub/Sub push notifications."""
    if not authorization_header or not authorization_header.startswith("Bearer "):
        return False
    token_str = authorization_header[len("Bearer "):]
    try:
        req = google_requests.Request()
        payload = id_token.verify_oauth2_token(token_str, req, audience=settings.gmail_push_audience)
        if payload.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
            return False
        if payload.get("email") != settings.gmail_push_service_account_email:
            return False
        return True
    except Exception:
        return False


def hash_password(password: str) -> str:
    if len(password.encode("utf-8")) > 72:
        raise ValueError("Password must be at most 72 bytes")
    return pwd_context.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    if not plain or not hashed or len(plain.encode("utf-8")) > 72:
        return False
    try:
        return pwd_context.verify(plain, hashed)
    except Exception:
        return False


async def hash_password_async(password: str) -> str:
    return await asyncio.to_thread(hash_password, password)


async def verify_password_async(plain: str, hashed: str) -> bool:
    return await asyncio.to_thread(verify_password, plain, hashed)


def create_access_token(subject: str, expires_delta: timedelta | None = None) -> str:
    expire = datetime.now(timezone.utc) + (expires_delta or timedelta(minutes=settings.jwt_access_token_expire_minutes))
    to_encode = {"sub": subject, "exp": expire, "jti": str(uuid.uuid4())}
    return jwt.encode(to_encode, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def verify_access_token(token: str) -> dict | None:
    try:
        return jwt.decode(token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm])
    except JWTError:
        return None


async def is_token_blacklisted(token: str) -> bool:
    """Check if a JWT's jti is revoked in Redis or local fallback cache."""
    try:
        payload = jwt.decode(token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm])
        jti = payload.get("jti")
        if not jti:
            return False
        now = time.time()
        if jti in _REVOKED_FALLBACK:
            if _REVOKED_FALLBACK[jti] > now:
                return True
            _REVOKED_FALLBACK.pop(jti, None)
        from core.redis_client import get_redis_or_none
        redis = await get_redis_or_none()
        if redis is not None:
            return bool(await redis.get(f"blacklist:{jti}"))
        return False
    except Exception:
        return False


async def blacklist_token(token: str) -> None:
    """Revoke a JWT until its natural expiry in Redis and local fallback cache."""
    try:
        payload = jwt.decode(token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm])
        jti = payload.get("jti")
        if not jti:
            return
        exp = payload.get("exp", 0)
        ttl = max(int(exp - datetime.now(timezone.utc).timestamp()), 1)
        now = time.time()
        _prune_dict(_REVOKED_FALLBACK, now)
        _REVOKED_FALLBACK[jti] = now + ttl
        from core.redis_client import get_redis_or_none
        redis = await get_redis_or_none()
        if redis is not None:
            await redis.setex(f"blacklist:{jti}", ttl, "1")
    except Exception:
        pass


async def store_ephemeral_token(key: str, value: str, ttl_seconds: int = 300) -> None:
    """Store a single-use token (e.g. OAuth nonce/exchange code) in Redis with in-memory fallback."""
    now = time.time()
    _prune_dict(_EPHEMERAL_FALLBACK, now)
    from core.redis_client import get_redis_or_none
    redis = await get_redis_or_none()
    if redis is not None:
        await redis.setex(key, ttl_seconds, value)
        return
    _EPHEMERAL_FALLBACK[key] = (value, now + ttl_seconds)


async def consume_ephemeral_token(key: str) -> str | None:
    """Atomically read and delete a single-use token."""
    from core.redis_client import get_redis_or_none
    redis = await get_redis_or_none()
    if redis is not None:
        return await redis.getdel(key)
    entry = _EPHEMERAL_FALLBACK.pop(key, None)
    if not entry:
        return None
    val, expires_at = entry
    return val if expires_at > time.time() else None


_RATE_LIMIT_LUA = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1]))
end
return count
"""


async def check_rate_limit(key: str, max_hits: int, window_seconds: int) -> bool:
    """Return True if under rate limit, False if limit exceeded."""
    from core.redis_client import get_redis_or_none
    redis = await get_redis_or_none()
    if redis is not None:
        count = await redis.eval(_RATE_LIMIT_LUA, 1, f"rl:{key}", window_seconds)
        return int(count) <= max_hits
    now = time.monotonic()
    hits = _RATE_FALLBACK.setdefault(key, [])
    hits[:] = [t for t in hits if t > now - window_seconds]
    if len(hits) >= max_hits:
        return False
    hits.append(now)
    return True


def _master_admin_emails() -> set[str]:
    raw = os.getenv("MASTER_ADMIN_EMAIL") or settings.master_admin_email or ""
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


def is_master_account(email: str | None) -> bool:
    return bool(email and email.strip().lower() in _master_admin_emails())


async def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(security_bearer)) -> str:
    payload = verify_access_token(credentials.credentials)
    if payload is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    if await is_token_blacklisted(credentials.credentials):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token has been revoked")
    user_email = payload.get("sub")
    if not user_email:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token payload")
    return user_email


async def require_doctor(credentials: HTTPAuthorizationCredentials = Depends(security_bearer)) -> str:
    payload = verify_access_token(credentials.credentials)
    if payload is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    if await is_token_blacklisted(credentials.credentials):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token has been revoked")
    user_email = (payload.get("sub") or "").strip().lower()
    role = (payload.get("role") or "").lower()
    expected_doc = (settings.doctor_email or "").strip().lower()
    if not user_email:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token payload")
    if is_master_account(user_email) or role in ("doctor", "admin") or (expected_doc and user_email == expected_doc):
        return user_email
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions")


# ---- Multi-Role JWT (patient / doctor / admin) ----

def create_staff_access_token(
    subject: str,
    role: str,
    doctor_id: str | None = None,
    expires_delta: timedelta | None = None,
) -> str:
    expire = datetime.now(timezone.utc) + (expires_delta or timedelta(minutes=settings.jwt_access_token_expire_minutes))
    to_encode = {"sub": subject, "role": role.lower(), "exp": expire, "jti": str(uuid.uuid4())}
    if doctor_id:
        to_encode["doctor_id"] = doctor_id
    return jwt.encode(to_encode, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def create_patient_access_token(
    subject: str,
    expires_delta: timedelta | None = None,
    amr: str = "password",
) -> str:
    expire = datetime.now(timezone.utc) + (expires_delta or timedelta(minutes=settings.jwt_access_token_expire_minutes))
    to_encode = {"sub": subject, "role": "patient", "amr": amr, "exp": expire, "jti": str(uuid.uuid4())}
    return jwt.encode(to_encode, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


async def get_current_staff(
    credentials: HTTPAuthorizationCredentials = Depends(security_bearer),
) -> dict:
    payload = verify_access_token(credentials.credentials)
    if payload is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    if await is_token_blacklisted(credentials.credentials):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token has been revoked")
    role = (payload.get("role") or "").lower()
    user_email = payload.get("sub")
    if not user_email:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token payload")

    is_master = is_master_account(user_email)
    if not is_master and role not in ("doctor", "admin"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Staff role required")
    return {
        "email": user_email,
        "role": "admin" if (is_master and role not in ("doctor", "admin")) else role,
        "doctor_id": payload.get("doctor_id"),
        "is_master": is_master,
    }


async def require_admin(staff: dict = Depends(get_current_staff)) -> dict:
    if staff["role"] != "admin" and not staff.get("is_master"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin role required")
    return staff


async def require_staff_doctor(staff: dict = Depends(get_current_staff)) -> dict:
    if staff["role"] != "doctor" and not staff.get("is_master"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Doctor role required")
    if not staff.get("is_master") and not staff.get("doctor_id"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Doctor role requires doctor_id")
    return staff


async def get_current_patient(
    credentials: HTTPAuthorizationCredentials = Depends(security_bearer),
) -> str:
    payload = verify_access_token(credentials.credentials)
    if payload is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    if await is_token_blacklisted(credentials.credentials):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token has been revoked")
    user_email = payload.get("sub")
    if not user_email:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token payload")
    if (payload.get("role") or "").lower() != "patient" and not is_master_account(user_email):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Patient role required")
    return user_email
