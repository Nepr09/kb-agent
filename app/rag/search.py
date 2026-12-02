import re

from ollama import AsyncClient
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.db.models import Chunk


async def search_similar_chunks(
    db: AsyncSession,
    org_id: str,
    query: str,
    limit: int = 8,
) -> list[Chunk]:
    """
    Гибридный поиск: сначала ищет точные совпадения ключевых слов (ILIKE),
    затем дополняет результат семантическим (векторным) поиском.
    """
    words = [w for w in re.findall(r"[а-яА-ЯёЁa-zA-Z0-9-]+", query) if len(w) > 2]

    exact_chunks: list[Chunk] = []
    if words:
        conditions = [Chunk.text.ilike(f"%{word}%") for word in words]
        exact_stmt = (
            select(Chunk)
            .where(Chunk.org_id == org_id, or_(*conditions))
            .options(selectinload(Chunk.document))
            .limit(limit)
        )
        exact_res = await db.execute(exact_stmt)
        exact_chunks = list(exact_res.scalars().all())

    # 1. Получаем эмбеддинг для семантического поиска
    client = AsyncClient(host=settings.OLLAMA_BASE_URL)
    response = await client.embeddings(
        model=settings.EMBEDDING_MODEL, prompt=query
    )
    query_embedding = response["embedding"]

    # 2. Векторный поиск
    vector_stmt = (
        select(Chunk)
        .where(Chunk.org_id == org_id)
        .options(selectinload(Chunk.document))
        .order_by(Chunk.embedding.cosine_distance(query_embedding))
        .limit(limit)
    )
    vector_res = await db.execute(vector_stmt)
    vector_chunks = list(vector_res.scalars().all())

    # 3. Объединяем результаты без дубликатов
    seen_ids = {c.id for c in exact_chunks}
    combined = list(exact_chunks)
    for chunk in vector_chunks:
        if chunk.id not in seen_ids:
            seen_ids.add(chunk.id)
            combined.append(chunk)
        if len(combined) >= limit:
            break

    return combined
