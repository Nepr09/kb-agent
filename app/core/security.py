import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import bcrypt
import jwt

from app.core.config import settings

# bcrypt напрямую (passlib не поддерживается и конфликтует с bcrypt>=4.1).
# Хэши формата $2b$ от passlib остаются совместимыми.

def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Проверяет, совпадает ли введенный пароль с хэшем в БД."""
    try:
        return bcrypt.checkpw(
            plain_password.encode("utf-8"), hashed_password.encode("utf-8")
        )
    except (ValueError, TypeError):
        return False

def get_password_hash(password: str) -> str:
    """Создает bcrypt-хэш из пароля."""
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

def new_refresh_token() -> str:
    """Генерирует криптостойкий refresh-токен (хранится в БД только в виде хэша)."""
    return secrets.token_urlsafe(48)


def hash_token(token: str) -> str:
    """SHA-256 хэш токена: в БД не хранится сырое значение."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_access_token(subject: str | Any, expires_delta: timedelta | None = None) -> str:
    """Создает JWT-токен. В поле 'sub' (subject) кладем ID пользователя."""
    now = datetime.now(UTC)
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)

    to_encode = {
        "sub": str(subject),
        "iat": now,
        "exp": expire,
        # jti упрощает аудит и будущий механизм отзыва токенов.
        "jti": uuid.uuid4().hex,
    }
    encoded_jwt = jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
    return encoded_jwt