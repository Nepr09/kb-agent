from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

# --- СХЕМЫ ДЛЯ АВТОРИЗАЦИИ ---

class UserCreate(BaseModel):
    email: EmailStr
    # bcrypt учитывает только первые 72 байта пароля, поэтому более длинные
    # пароли не должны приниматься (иначе разные пароли могут совпасть).
    password: str = Field(
        ...,
        min_length=8,
        max_length=72,
        description="Пароль от 8 до 72 символов",
    )
    org_name: str = Field(
        ..., min_length=2, max_length=100, description="Название компании"
    )

    @field_validator("email")
    @classmethod
    def _normalize_email(cls, value: str) -> str:
        return value.strip().lower()

    @field_validator("password")
    @classmethod
    def _check_bcrypt_byte_limit(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 72:
            raise ValueError("Пароль слишком длинный: максимум 72 байта в UTF-8")
        return value

    @field_validator("org_name")
    @classmethod
    def _normalize_org_name(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 2:
            raise ValueError("Название компании должно содержать минимум 2 символа")
        return value

class UserResponse(BaseModel):
    id: UUID
    email: EmailStr
    org_id: UUID

    model_config = ConfigDict(from_attributes=True)

class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"

# --- СХЕМЫ ДЛЯ ЧАТА ---

class ChatRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=1000, description="Вопрос пользователя")
    session_id: UUID | None = Field(None, description="ID сессии (если None, будет создана новая)")

class Source(BaseModel):
    filename: str
    text: str

class DocumentResponse(BaseModel):
    id: UUID
    filename: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)

class ChatResponse(BaseModel):
    answer: str
    session_id: UUID
    sources: list[Source] = Field(default_factory=list)

# --- СХЕМЫ ДЛЯ АУДИТА ---

class AuditLogResponse(BaseModel):
    id: UUID
    user_id: UUID
    question: str
    tools_used: list
    steps: int
    result: str
    suspicious_flags: dict
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)