import uuid
from typing import Annotated
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.db.models import User
from app.api.auth import get_current_user
from app.agent.loop import run_agent
from app.schemas import ChatRequest, ChatResponse
from app.core.config import settings

router = APIRouter(prefix="/chat", tags=["Chat"])

@router.post("/", response_model=ChatResponse)
async def chat(
    request: ChatRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    db: AsyncSession = Depends(get_db)
):
    # 1. Определяем ID сессии. Если клиент не прислал, генерируем новый.
    # Это позволяет вести несколько независимых диалогов с агентом.
    current_session_id = request.session_id or uuid.uuid4()

    # 2. Передаем управление агенту. 
    # org_id и user_id берем СТРОГО из токена (current_user), а не из запроса!
    answer = await run_agent(
        db=db,
        session_id=current_session_id,
        org_id=current_user.org_id,
        user_id=current_user.id,
        question=request.question
    )

    # 3. Возвращаем ответ и ID сессии (чтобы клиент мог продолжить диалог)
    return ChatResponse(
        answer=answer,
        session_id=current_session_id,
        sources=[] # Агент возвращает ответ текстом, источники упоминаются внутри ответа
    )