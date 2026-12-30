import asyncio
import time
import redis.asyncio as aioredis
from .config import settings

redis_client: aioredis.Redis | None = None
_redis_down_until: float = 0.0


async def get_redis() -> aioredis.Redis:
    global redis_client
    if redis_client is None:
        redis_client = aioredis.from_url(
            settings.redis_url,
            encoding="utf-8",
            decode_responses=True,
            socket_connect_timeout=3.0,
            socket_timeout=1.5,
            retry_on_timeout=False,
        )
    return redis_client


_probe: asyncio.Task[aioredis.Redis | None] | None = None


async def _probe_redis() -> aioredis.Redis | None:
    global _redis_down_until
    try:
        client = await get_redis()
        # Only bound the optional local fallback. Deployed brokers retain
        # the configured socket/connect timeouts for revocation checks.
        budget = 0.2 if settings.app_env.lower() in {"development", "test"} else None
        async with asyncio.timeout(budget):
            await client.ping()
        _redis_down_until = 0.0
        return client
    except Exception:
        _redis_down_until = time.monotonic() + 30.0
        return None


async def get_redis_or_none() -> aioredis.Redis | None:
    """Share one in-flight ping per event loop, with 30s backoff on failure."""
    global _probe
    if time.monotonic() < _redis_down_until:
        return None
    loop = asyncio.get_running_loop()
    if _probe is None or _probe.done() or _probe.get_loop() is not loop:
        _probe = loop.create_task(_probe_redis())
    # A disconnected caller must not cancel other requests' shared probe.
    return await asyncio.shield(_probe)
