from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import get_current_user
from app.db.models import AuditLog, User
from app.db.session import get_db
from app.rag.ingest import ingest_text
from app.schemas import AuditLogResponse

router = APIRouter(prefix="/admin", tags=["Admin"])

@router.post("/documents")
async def upload_document(
    file: Annotated[UploadFile, File(description="Текстовый файл (.txt)")],
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)] 
):
    # 1. Проверяем расширение файла
    if not file.filename.endswith(".txt"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only .txt files are supported for now"
        )

    # 2. Читаем и декодируем файл
    content = await file.read()
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File must be UTF-8 encoded"
        )

    if not text.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File is empty"
        )

    # 3. Передаем в RAG-модуль (org_id берем из токена!)
    document = await ingest_text(
        db=db,
        org_id=current_user.org_id,
        filename=file.filename,
        text=text
    )

    return {
        "message": "Document uploaded and processed successfully",
        "document_id": document.id,
        "filename": document.filename
    }

@router.get("/audit", response_model=list[AuditLogResponse])
async def get_audit_logs(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)]  # <-- Исправлено
):
    # 1. Проверяем, что пользователь - админ
    if not current_user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Доступ запрещен. Требуются права администратора."
        )

    # 2. Достаем логи СТРОГО своей организации (сортируем от новых к старым)
    stmt = (
        select(AuditLog)
        .where(AuditLog.org_id == current_user.org_id)
        .order_by(AuditLog.created_at.desc())
        .limit(50)
    )
    result = await db.execute(stmt)
    return result.scalars().all()