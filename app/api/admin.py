import asyncio
import os
import re
import uuid
from pathlib import Path
from typing import Annotated

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from ollama import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import get_current_user
from app.core.config import settings
from app.core.limits import check_upload_rate_limit
from app.db.models import AuditLog, Chunk, Document, User
from app.db.session import get_db
from app.rag.extract import SUPPORTED_EXTENSIONS, extract_text_async
from app.rag.ingest import EMBEDDING_CONCURRENCY, _embed_text, ingest_text
from app.schemas import AuditLogResponse, DocumentResponse

router = APIRouter(prefix="/admin", tags=["Admin"])

MAX_UPLOAD_SIZE = 10 * 1024 * 1024  # 10 МБ
MAX_FILENAME_LENGTH = 200
# Имя файла потом попадает в ответы LLM и интерфейс, поэтому убираем всё,
# кроме безопасных символов (защита от инъекций через имя файла).
_UNSAFE_FILENAME_CHARS = re.compile(r"[^\w\-. ()\[\]]+", re.UNICODE)


def _sanitize_filename(raw_name: str) -> str:
    filename = os.path.basename(raw_name.replace("\\", "/"))
    filename = _UNSAFE_FILENAME_CHARS.sub("_", filename).strip(" ._")
    if len(filename) <= MAX_FILENAME_LENGTH:
        return filename

    # Обрезаем длинное имя, сохраняя расширение (иначе .txt потеряется).
    stem, dot, extension = filename.rpartition(".")
    if dot and extension:
        keep = MAX_FILENAME_LENGTH - len(extension) - 1
        return f"{stem[:keep]}.{extension}"
    return filename[:MAX_FILENAME_LENGTH]


@router.post("/documents")
async def upload_document(
    file: Annotated[UploadFile, File(description="Текстовый файл (.txt)")],
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)]
):
    # 1. Загружать документы может только администратор организации
    if not current_user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Доступ запрещен. Требуются права администратора."
        )

    # Загрузка запускает эмбеддинги — ограничиваем частоту.
    await check_upload_rate_limit(str(current_user.id))

    # 2. Проверяем имя и расширение файла
    if not file.filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Filename is required"
        )
    filename = _sanitize_filename(file.filename)
    if not filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Filename contains no valid characters"
        )
    extension = Path(filename).suffix.lower()
    if extension not in SUPPORTED_EXTENSIONS:
        supported = ", ".join(sorted(SUPPORTED_EXTENSIONS))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file format. Allowed: {supported}",
        )

    # 3. Читаем файл с ограничением размера (защита от DoS по памяти)
    content = await file.read(MAX_UPLOAD_SIZE + 1)
    if len(content) > MAX_UPLOAD_SIZE:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File is too large. Maximum size is {MAX_UPLOAD_SIZE // (1024 * 1024)} MB"
        )

    try:
        text = await extract_text_async(filename, content)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    # 4. Передаем в RAG-модуль (org_id берем из токена!)
    try:
        document = await ingest_text(
            db=db,
            org_id=current_user.org_id,
            filename=filename,
            text=text
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    return {
        "message": "Document uploaded and processed successfully",
        "document_id": document.id,
        "filename": document.filename
    }

@router.get("/documents", response_model=list[DocumentResponse])
async def list_documents(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Список документов организации (только администратор)."""
    if not current_user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Доступ запрещен. Требуются права администратора.",
        )
    stmt = (
        select(Document)
        .where(Document.org_id == current_user.org_id)
        .order_by(Document.created_at.desc())
    )
    result = await db.execute(stmt)
    return result.scalars().all()


@router.delete("/documents/{document_id}")
async def delete_document(
    document_id: uuid.UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Удаляет документ организации вместе с его чанками (только администратор)."""
    if not current_user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Доступ запрещен. Требуются права администратора.",
        )
    stmt = select(Document).where(
        Document.id == document_id,
        Document.org_id == current_user.org_id,
    )
    document = (await db.execute(stmt)).scalar_one_or_none()
    if document is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Документ не найден",
        )
    await db.delete(document)
    await db.commit()
    return {"message": "Document deleted", "document_id": str(document_id)}


@router.post("/documents/{document_id}/reindex")
async def reindex_document(
    document_id: uuid.UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """Пересчитывает эмбеддинги чанков документа (например, после смены модели)."""
    if not current_user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Доступ запрещен. Требуются права администратора.",
        )

    # Переиндексация тоже считает эмбеддинги.
    await check_upload_rate_limit(str(current_user.id))

    stmt = select(Document).where(
        Document.id == document_id,
        Document.org_id == current_user.org_id,
    )
    document = (await db.execute(stmt)).scalar_one_or_none()
    if document is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Документ не найден",
        )

    chunks_stmt = select(Chunk).where(Chunk.document_id == document.id)
    chunks = list((await db.execute(chunks_stmt)).scalars().all())
    if not chunks:
        return {"message": "No chunks to reindex", "document_id": str(document_id)}

    client = AsyncClient(host=settings.OLLAMA_BASE_URL)
    semaphore = asyncio.Semaphore(EMBEDDING_CONCURRENCY)
    embeddings = await asyncio.gather(
        *(_embed_text(client, chunk.text, semaphore) for chunk in chunks)
    )
    for chunk, embedding in zip(chunks, embeddings, strict=True):
        chunk.embedding = embedding
    await db.commit()

    return {
        "message": "Document reindexed",
        "document_id": str(document_id),
        "chunks": len(chunks),
    }


@router.get("/audit", response_model=list[AuditLogResponse])
async def get_audit_logs(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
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
        .limit(limit)
        .offset(offset)
    )
    result = await db.execute(stmt)
    return result.scalars().all()
