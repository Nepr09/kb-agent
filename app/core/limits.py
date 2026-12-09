import asyncio
import logging
import time
from collections import defaultdict

from fastapi import HTTPException, status

from app.core.config import settings

logger = logging.getLogger(__name__)

# Лимиты
RATE_LIMIT_MAX_REQUESTS = 10  # 10 запросов к чату
RATE_LIMIT_WINDOW_SECONDS = 60  # за 1 минуту
MAX_QUESTION_LENGTH = 1000

# Логин ограничиваем жёстче — защита от перебора паролей.
LOGIN_RATE_LIMIT_MAX_REQUESTS = 5
# Дополнительный лимит логина по IP (перебор по многим аккаунтам).
LOGIN_IP_RATE_LIMIT_MAX_REQUESTS = 20
# Регистрация создаёт организацию — ограничиваем создание аккаунтов.
REGISTER_RATE_LIMIT_MAX_REQUESTS = 5
# Загрузка документов запускает эмбеддинги, поэтому тоже лимитируется.
UPLOAD_RATE_LIMIT_MAX_REQUESTS = 10

# Fallback-хранилище в памяти процесса (для одного воркера/локальной разработки).
# Формат: { "user_id": [timestamp1, timestamp2, ...] }
_request_history: dict[str, list[float]] = defaultdict(list)

# Периодически вычищаем записи «забытых» пользователей, чтобы словарь
# не рос бесконечно (иначе это утечка памяти в долгоживущем процессе).
_PRUNE_EVERY_REQUESTS = 100
_requests_since_prune = 0

# Ленивый клиент Redis: не импортируем пакет, если он не установлен,
# и не роняем приложение без Redis.
_redis_client = None
_redis_loop = None


def _get_redis():
    global _redis_client, _redis_loop

    url = getattr(settings, "REDIS_URL", None)
    if not url:
        return None

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    # Клиент redis.asyncio привязан к event loop. Если loop сменился
    # (например, в тестах с функциональным scope), пересоздаём клиент.
    if _redis_client is not None and _redis_loop is loop:
        return _redis_client

    try:
        import redis.asyncio as aioredis
    except ImportError:  # redis не установлен — работаем в памяти
        return None

    _redis_client = aioredis.from_url(url, encoding="utf-8", decode_responses=True)
    _redis_loop = loop
    return _redis_client


def _prune_stale_entries(now: float) -> None:
    stale_keys = [
        key
        for key, timestamps in _request_history.items()
        if not timestamps or now - timestamps[-1] >= RATE_LIMIT_WINDOW_SECONDS
    ]
    for key in stale_keys:
        _request_history.pop(key, None)


def _check_rate_limit_in_memory(
    user_id: str,
    max_requests: int = RATE_LIMIT_MAX_REQUESTS,
) -> None:
    global _requests_since_prune

    now = time.time()
    history = [
        ts for ts in _request_history.get(user_id, [])
        if now - ts < RATE_LIMIT_WINDOW_SECONDS
    ]

    if len(history) >= max_requests:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Превышен лимит запросов ({max_requests} в минуту). "
                "Пожалуйста, подождите."
            ),
        )

    history.append(now)
    _request_history[user_id] = history

    _requests_since_prune += 1
    if _requests_since_prune >= _PRUNE_EVERY_REQUESTS:
        _requests_since_prune = 0
        _prune_stale_entries(now)


async def _check_rate_limit_redis(
    client,
    user_id: str,
    max_requests: int = RATE_LIMIT_MAX_REQUESTS,
    prefix: str = "chat",
) -> None:
    key = f"ratelimit:{prefix}:{user_id}"
    now = time.time()
    window_start = now - RATE_LIMIT_WINDOW_SECONDS

    # Скользящее окно: удаляем старые отметки и считаем текущие.
    pipe = client.pipeline()
    pipe.zremrangebyscore(key, 0, window_start)
    pipe.zcard(key)
    results = await pipe.execute()
    count = int(results[1])

    if count >= max_requests:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Превышен лимит запросов ({max_requests} в минуту). "
                "Пожалуйста, подождите."
            ),
        )

    pipe = client.pipeline()
    pipe.zadd(key, {f"{now}:{user_id}": now})
    pipe.expire(key, RATE_LIMIT_WINDOW_SECONDS)
    await pipe.execute()


async def check_rate_limit(
    user_id: str,
    *,
    max_requests: int = RATE_LIMIT_MAX_REQUESTS,
    prefix: str = "chat",
) -> None:
    """
    Проверяет лимит запросов пользователя.

    Если задан REDIS_URL — используется распределённый лимит (корректно
    работает при нескольких воркерах/репликах). Иначе — лимит в памяти.
    """
    client = _get_redis()
    if client is not None:
        try:
            await _check_rate_limit_redis(client, user_id, max_requests, prefix)
            return
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 - Redis недоступен: не блокируем чат
            logger.warning("Rate limit Redis недоступен, fallback в память: %s", exc)

    _check_rate_limit_in_memory(user_id, max_requests)


async def check_login_rate_limit(identifier: str) -> None:
    """Ограничивает попытки входа (защита от перебора паролей)."""
    await check_rate_limit(
        identifier,
        max_requests=LOGIN_RATE_LIMIT_MAX_REQUESTS,
        prefix="login",
    )


async def check_ip_rate_limit(ip_address: str) -> None:
    """Глобальный лимит попыток входа с одного IP (перебор по многим аккаунтам)."""
    await check_rate_limit(
        ip_address,
        max_requests=LOGIN_IP_RATE_LIMIT_MAX_REQUESTS,
        prefix="login-ip",
    )


async def check_register_rate_limit(ip_address: str) -> None:
    """Ограничивает создание аккаунтов/организаций с одного IP."""
    await check_rate_limit(
        ip_address,
        max_requests=REGISTER_RATE_LIMIT_MAX_REQUESTS,
        prefix="register",
    )


async def check_upload_rate_limit(user_id: str) -> None:
    """Ограничивает частоту загрузок/переиндексации документов."""
    await check_rate_limit(
        user_id,
        max_requests=UPLOAD_RATE_LIMIT_MAX_REQUESTS,
        prefix="upload",
    )


def check_question_length(question: str) -> None:
    """Проверяет длину вопроса (дополнительно к Pydantic)."""
    if len(question) > MAX_QUESTION_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Вопрос слишком длинный. Максимум {MAX_QUESTION_LENGTH} символов.",
        )
