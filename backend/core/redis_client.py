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


async def get_redis_or_none() -> aioredis.Redis | None:
    """Return a reachable Redis client, or None with 30s backoff when unreachable."""
    global _redis_down_until
    now = time.monotonic()
    if now < _redis_down_until:
        return None
    try:
        client = await get_redis()
        await client.ping()
        _redis_down_until = 0.0
        return client
    except Exception:
        _redis_down_until = now + 30.0
        return None
