from typing import List
from ollama import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from app.db.models import Chunk
from app.core.config import settings

async def search_similar_chunks(
    db: AsyncSession, 
    org_id: str, 
    query: str, 
    limit: int = 3
) -> List[Chunk]:
    """
    Ищет наиболее похожие чанки по запросу.
    ВАЖНО: Фильтрация по org_id происходит на уровне SQL-запроса.
    """
    # 1. Инициализируем клиент Ollama и получаем эмбеддинг для вопроса
    client = AsyncClient(host=settings.OLLAMA_BASE_URL)
    response = await client.embeddings(
        model=settings.EMBEDDING_MODEL,
        prompt=query
    )
    query_embedding = response["embedding"]

    # 2. Формируем SQL-запрос
    stmt = (
        select(Chunk)
        .where(Chunk.org_id == org_id)  # Изоляция данных!
        # ГОВОРИМ SQLALCHEMY: сразу подгрузи связанный документ, 
        # чтобы потом не было ошибки MissingGreenlet
        .options(selectinload(Chunk.document)) 
        .order_by(Chunk.embedding.cosine_distance(query_embedding))
        .limit(limit)
    )

    # 3. Выполняем запрос к БД
    result = await db.execute(stmt)
    chunks = result.scalars().all()
    
    return list(chunks)