import time
from collections import defaultdict
from fastapi import HTTPException, Request
from starlette.middleware.base import BaseHTTPMiddleware

_SKIP_PREFIXES = ("/api/admin", "/webhooks", "/api/health", "/health")


class RateLimiter(BaseHTTPMiddleware):
    """Lightweight per-IP sliding-window RPM limiter for public endpoints."""

    def __init__(self, app, requests_per_minute: int = 60):
        super().__init__(app)
        self.requests_per_minute = max(1, requests_per_minute)
        self._hits: dict[str, list[float]] = defaultdict(list)

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if any(path.startswith(prefix) for prefix in _SKIP_PREFIXES):
            return await call_next(request)

        now = time.monotonic()
        ip = request.client.host if request.client else "unknown"
        bucket = self._hits[ip]
        bucket[:] = [t for t in bucket if t > now - 60.0]

        if len(bucket) >= self.requests_per_minute:
            raise HTTPException(status_code=429, detail="Rate limit exceeded")

        bucket.append(now)
        if len(self._hits) > 5000:
            stale = [k for k, v in self._hits.items() if not v or v[-1] <= now - 60.0]
            for k in stale:
                self._hits.pop(k, None)

        return await call_next(request)
