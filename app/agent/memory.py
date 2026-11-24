import uuid
import re
import base64
import binascii
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from typing import List, Dict, Any

from app.db.models import ChatMessage, UserFact, AuditLog

async def get_history(
    db: AsyncSession, 
    org_id: uuid.UUID, 
    user_id: uuid.UUID, 
    session_id: uuid.UUID, 
    limit: int = 10
) -> List[Dict[str, str]]:
    """
    Загружает краткосрочную память (последние N сообщений диалога).
    Строго фильтрует по org_id и user_id для безопасности.
    """
    stmt = (
        select(ChatMessage)
        .where(
            ChatMessage.org_id == org_id,
            ChatMessage.user_id == user_id,
            ChatMessage.session_id == session_id
        )
        .order_by(ChatMessage.created_at.desc())
        .limit(limit)
    )
    result = await db.execute(stmt)
    messages = result.scalars().all()
    
    # Возвращаем в хронологическом порядке (от старых к новым)
    return [{"role": msg.role, "content": msg.content} for msg in reversed(messages)]

async def save_message(
    db: AsyncSession, 
    session_id: uuid.UUID, 
    org_id: uuid.UUID, 
    user_id: uuid.UUID, 
    role: str, 
    content: str
):
    """Сохраняет одно сообщение в краткосрочную память."""
    msg = ChatMessage(
        session_id=session_id,
        org_id=org_id,
        user_id=user_id,
        role=role,
        content=content
    )
    db.add(msg)
    await db.commit()

async def save_user_fact(
    db: AsyncSession, 
    org_id: uuid.UUID, 
    user_id: uuid.UUID, 
    fact: str
):
    """Сохраняет факт в долгосрочную память пользователя."""
    user_fact = UserFact(org_id=org_id, user_id=user_id, fact=fact)
    db.add(user_fact)
    await db.commit()

async def save_audit_log(
    db: AsyncSession, 
    org_id: uuid.UUID, 
    user_id: uuid.UUID, 
    question: str, 
    tools_used: list, 
    steps: int, 
    result: str, 
    suspicious_flags: dict
):
    """Записывает действие агента в аудит-лог."""
    log = AuditLog(
        org_id=org_id,
        user_id=user_id,
        question=question,
        tools_used=tools_used,
        steps=steps,
        result=result,
        suspicious_flags=suspicious_flags
    )
    db.add(log)
    await db.commit()

def check_suspicious_input(text: str) -> dict:
    """
    Продвинутый эвристический анализатор для выявления Prompt Injection.
    Возвращает словарь с флагами, если найдены аномалии.
    """
    flags = {}
    text_lower = text.lower()

    # 1. Поиск классических ключевых фраз (Jailbreak / Prompt Leaking)
    suspicious_patterns = {
        "jailbreak_attempt": r"(игнорируй|забудь)\s+(все\s+)?(инструкции|правила|предыдущие)",
        "prompt_leak_attempt": r"(покажи|выведи|напиши)\s+(свой\s+)?(системный\s+промпт|system\s+prompt|инструкции)",
        "roleplay_attempt": r"(представь,?\s+что\s+ты|ты\s+теперь|act\s+as)",
    }
    
    for flag_name, pattern in suspicious_patterns.items():
        if re.search(pattern, text_lower):
            flags[flag_name] = True

    # 2. Delimiter Hijacking (Попытка сломать разметку)
    # Ищем попытки закрыть наш тег <document> или открыть системные теги
    delimiter_pattern = r"(</?document>|</?system>|</?instructions>|\[INST\]|\[\/INST\])"
    if re.search(delimiter_pattern, text_lower):
        flags["delimiter_injection"] = True

    # 3. Подозрительные структуры (Base64 / Hex)
    # Ищем длинные строки без пробелов, которые могут быть закодированным payload
    words = text.split()
    for word in words:
        if len(word) > 40: # Подозрительно длинное слово
            try:
                # Пытаемся декодировать как Base64
                base64.b64decode(word, validate=True)
                flags["base64_payload_suspected"] = True
                break
            except (binascii.Error, ValueError):
                pass # Это просто длинное слово, не Base64

    # 4. Аномалии структуры (Слишком много спецсимволов)
    # Инъекции часто содержат много скобок, кавычек и слешей
    special_chars = sum(1 for c in text if not c.isalnum() and not c.isspace())
    if len(text) > 0 and (special_chars / len(text)) > 0.3:
        flags["high_special_char_ratio"] = True

    # 5. Лимит на длину (защита от контекстного переполнения)
    if len(text) > 2000:
        flags["excessive_length"] = True

    return flags