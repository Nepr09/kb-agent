from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field

# --- СХЕМЫ ДЛЯ АВТОРИЗАЦИИ ---

class UserCreate(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=8, description="Пароль минимум 8 символов")
    org_name: str = Field(..., min_length=2, description="Название компании")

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