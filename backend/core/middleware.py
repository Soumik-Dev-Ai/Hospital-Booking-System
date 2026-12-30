import time
import math
import hashlib
import uuid
from collections import defaultdict
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

import structlog
from core.config import settings
from core.logging import get_logger
from core.metrics import metrics

logger = get_logger("middleware")

_SKIP_RATE_LIMIT_PATHS = {"/ready", "/health", "/api/health", "/api/v1/health", "/docs", "/openapi.json", "/redoc", "/favicon.ico"}
_AUTH_PREFIXES = (
    "/api/v1/auth/login",
    "/api/v1/auth/staff/login",
    "/api/v1/auth/forgot-password",
    "/api/v1/auth/google/exchange",
    "/api/patient/login",
    "/api/patient/register",
    "/api/patient/magic-link",
)
_BLOCKED_WEBHOOK_CTYPES = {
    "application/pdf",
    "application/x-executable",
    "application/octet-stream",
    "application/zip",
}


class RequestTracingMiddleware(BaseHTTPMiddleware):
    """Bind per-request correlation_id, log duration, and record http.* metrics."""

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        req_id = request.headers.get("x-request-id") or str(uuid.uuid4())
        structlog.contextvars.bind_contextvars(correlation_id=req_id)
        start = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers.setdefault("x-trace-id", req_id)
            return response
        finally:
            duration = time.perf_counter() - start
            metrics.increment("http.requests.total")
            metrics.increment(f"http.status.{status_code // 100}xx")
            metrics.observe("http.request.duration", duration)
            if status_code == 409 and "appointments" in path:
                metrics.increment("booking.conflicts")
            logger.info(
                "http_request",
                method=request.method,
                path=request.url.path,
                status_code=status_code,
                duration_ms=round(duration * 1000, 2),
            )
            structlog.contextvars.unbind_contextvars("correlation_id")


class UnifiedSecurityMiddleware(BaseHTTPMiddleware):
    def __init__(self, app):
        super().__init__(app)
        self._buckets: dict[str, list[float]] = defaultdict(list)
        self._violations: dict[str, int] = defaultdict(int)

    def _get_ip(self, request: Request) -> str:
        # In managed PaaS behind reverse proxy, take immediate client or rightmost non-empty hop if needed.
        if request.client and request.client.host and request.client.host not in ("127.0.0.1", "::1"):
            return request.client.host
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
        return request.client.host if request.client else "unknown"

    def _prune(self, now: float, window: int) -> None:
        if len(self._buckets) > 5000:
            stale = [k for k, v in self._buckets.items() if not v or v[-1] <= now - window]
            for k in stale:
                self._buckets.pop(k, None)
        if len(self._violations) > 5000:
            self._violations.clear()

    async def dispatch(self, request: Request, call_next):
        path = request.url.path

        # 1. Attachment stripping for webhooks
        if "/webhooks" in path:
            ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
            if ctype in _BLOCKED_WEBHOOK_CTYPES:
                return JSONResponse(status_code=400, content={"detail": "Attachments dropped"})

        # 2. Sliding-window rate limiting with exponential auth backoff
        if path not in _SKIP_RATE_LIMIT_PATHS and not path.startswith("/webhooks"):
            ip = self._get_ip(request)
            is_auth = path.startswith(_AUTH_PREFIXES)
            is_public = path.startswith("/api/v1/public/")
            max_req = (
                settings.rate_limit_auth
                if is_auth
                else (settings.rate_limit_public if is_public else settings.rate_limit_general)
            )
            window = 60
            now = time.monotonic()
            self._prune(now, window)

            # Keep auth quotas tied to the network. Only verified staff claims
            # receive per-account read buckets. Authorization still runs downstream.
            principal = ip
            scope = next((prefix for prefix in _AUTH_PREFIXES if path.startswith(prefix)), "general")
            if path.startswith("/api/patient/") and not is_auth:
                scope = "patient"
            if is_public:
                scope = "slot-search"
                if path in {"/api/v1/public/clinic", "/api/v1/public/services", "/api/v1/public/doctors"}:
                    scope = path
                    max_req = settings.rate_limit_catalogue
            elif request.method == "GET" and not is_auth:
                from core.security import verify_access_token
                scheme, _, token = request.headers.get("authorization", "").partition(" ")
                claims = (verify_access_token(token) or {}) if scheme.lower() == "bearer" else {}
                if claims.get("role") in ("admin", "doctor") and claims.get("sub"):
                    principal = "staff:" + hashlib.sha256(claims["sub"].lower().encode()).hexdigest()
                    scope = path if path in {
                        "/api/appointments", "/api/patients", "/api/doctor/appointments", "/api/admin/worklist",
                        "/api/v1/service-records", "/api/v1/admin/patients/compliance",
                    } else "staff-read"
            key = f"{principal}:{scope}"
            timestamps = self._buckets[key]
            timestamps[:] = [t for t in timestamps if t > now - window]

            if len(timestamps) >= max_req:
                if is_auth:
                    self._violations[ip] += 1
                    retry_after = max(1, math.ceil(timestamps[0] + window - now), min(2 ** min(self._violations[ip], 9), 300))
                else:
                    retry_after = max(1, math.ceil(timestamps[0] + window - now))
                metrics.increment("http.status.4xx")
                metrics.increment("http.rate_limited")
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Rate limit exceeded"},
                    headers={"Retry-After": str(retry_after)},
                )

            if is_auth and ip in self._violations:
                self._violations[ip] = max(0, self._violations[ip] - 1)
            timestamps.append(now)

        # 3. Process request with correlation_id + metrics
        trace_id = request.headers.get("x-request-id") or str(uuid.uuid4())
        request.state.trace_id = trace_id
        structlog.contextvars.bind_contextvars(correlation_id=trace_id)
        start = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
        finally:
            duration = time.perf_counter() - start
            metrics.increment("http.requests.total")
            metrics.increment(f"http.status.{status_code // 100}xx")
            metrics.observe("http.request.duration", duration)
            if status_code == 409 and "appointments" in path:
                metrics.increment("booking.conflicts")
            structlog.contextvars.unbind_contextvars("correlation_id")

        # 4. Security headers
        response.headers["x-trace-id"] = trace_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"

        if status_code == 200 and path in {"/api/v1/public/services", "/api/v1/public/doctors"}:
            response.headers["Cache-Control"] = "private, max-age=60, must-revalidate"

        # 5. No-store cache on all PHI / authenticated API routes
        if path.startswith("/api") and not path.startswith(("/api/v1/public/", "/api/health")):
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"

        return response


def setup_security_middleware(app: FastAPI):
    app.add_middleware(UnifiedSecurityMiddleware)
