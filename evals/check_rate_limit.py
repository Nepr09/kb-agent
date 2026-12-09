"""Проверка, что rate limit использует Redis (а не fallback в память).

Запуск внутри контейнера:
    docker compose exec -T app python evals/check_rate_limit.py
"""
import asyncio
import uuid

from fastapi import HTTPException

from app.core.limits import RATE_LIMIT_MAX_REQUESTS, _get_redis, check_rate_limit


async def main() -> None:
    user_id = f"redis-check-{uuid.uuid4()}"
    client = _get_redis()
    print("redis_client:", type(client).__name__ if client is not None else None)

    allowed = 0
    for _ in range(RATE_LIMIT_MAX_REQUESTS):
        await check_rate_limit(user_id)
        allowed += 1

    try:
        await check_rate_limit(user_id)
        print("FAIL: 11-й запрос не заблокирован")
    except HTTPException as exc:
        print(f"11-й запрос заблокирован: {exc.status_code}")

    print(f"разрешено запросов: {allowed}")
    if client is not None:
        key = f"ratelimit:chat:{user_id}"
        exists = await client.exists(key)
        print(f"ключ {key} существует: {bool(exists)}")


if __name__ == "__main__":
    asyncio.run(main())
