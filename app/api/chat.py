import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.loop import run_agent
from app.api.auth import get_current_user
from app.core.limits import check_question_length, check_rate_limit
from app.db.models import User
from app.db.session import get_db
from app.schemas import ChatRequest, ChatResponse

router = APIRouter(prefix="/chat", tags=["Chat"])

@router.post("/", response_model=ChatResponse)
async def chat(
    request: ChatRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)]
):
    check_question_length(request.question)
    await check_rate_limit(str(current_user.id))

    current_session_id = request.session_id or uuid.uuid4()
    sources: list[dict] = []
    answer = await run_agent(
        db=db,
        session_id=current_session_id,
        org_id=current_user.org_id,
        user_id=current_user.id,
        question=request.question,
        sources_out=sources,
    )
    return ChatResponse(
        answer=answer,
        session_id=current_session_id,
        sources=sources,
    )