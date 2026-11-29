import time
from collections import defaultdict

from fastapi import HTTPException, status

# Хранилище в памяти (для пилота этого достаточно)
# Формат: { "user_id": [timestamp1, timestamp2, ...] }
_request_history = defaultdict(list)

# Лимиты
RATE_LIMIT_MAX_REQUESTS = 10  # 10 запросов
RATE_LIMIT_WINDOW_SECONDS = 60 # за 1 минуту
MAX_QUESTION_LENGTH = 1000

def check_rate_limit(user_id: str):
    """
    Проверяет, не превысил ли пользователь лимит запросов к чату.
    Вызывается перед каждым запросом в эндпоинте /chat.
    """
    now = time.time()
    
    # Очищаем старые запросы (старше 60 секунд)
    _request_history[user_id] = [
        ts for ts in _request_history[user_id] 
        if now - ts < RATE_LIMIT_WINDOW_SECONDS
    ]
    
    # Проверяем лимит
    if len(_request_history[user_id]) >= RATE_LIMIT_MAX_REQUESTS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Превышен лимит запросов ({RATE_LIMIT_MAX_REQUESTS} в минуту). Пожалуйста, подождите."
        )
    
    # Записываем текущий запрос
    _request_history[user_id].append(now)

def check_question_length(question: str):
    """Проверяет длину вопроса (дополнительно к Pydantic)."""
    if len(question) > MAX_QUESTION_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Вопрос слишком длинный. Максимум {MAX_QUESTION_LENGTH} символов."
        )