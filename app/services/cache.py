import logging
from functools import lru_cache

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import get_settings

logger = logging.getLogger(__name__)


@lru_cache
def get_redis_client() -> Redis:
    settings = get_settings()
    return Redis.from_url(settings.redis_url, decode_responses=True)


async def get_json(key: str) -> dict | None:
    try:
        raw = await get_redis_client().get(key)
    except RedisError as exc:
        logger.warning("cache_read_failed", extra={"cache_key": key, "error": str(exc)})
        return None

    if not raw:
        return None

    import json

    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


async def set_json(key: str, value: dict, ttl_seconds: int) -> None:
    import json

    try:
        await get_redis_client().set(key, json.dumps(value), ex=ttl_seconds)
    except RedisError as exc:
        logger.warning("cache_write_failed", extra={"cache_key": key, "error": str(exc)})
