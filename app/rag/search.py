import re

from ollama import AsyncClient
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.db.models import Chunk

# Косинусное расстояние: 0 — идентичные векторы, 2 — противоположные.
# Фрагменты дальше порога считаем нерелевантными и не отдаём модели.
MAX_COSINE_DISTANCE = 0.8


async def search_similar_chunks(
    db: AsyncSession,
    org_id: str,
    query: str,
    limit: int = 8,
    max_distance: float = MAX_COSINE_DISTANCE,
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

    # Если точные совпадения уже заполнили выдачу, эмбеддинги не нужны.
    if len(exact_chunks) >= limit:
        return exact_chunks[:limit]

    # 1. Получаем эмбеддинг для семантического поиска
    client = AsyncClient(host=settings.OLLAMA_BASE_URL)
    response = await client.embeddings(
        model=settings.EMBEDDING_MODEL, prompt=query
    )
    query_embedding = response["embedding"]

    distance = Chunk.embedding.cosine_distance(query_embedding)

    # 2. Векторный поиск с порогом релевантности
    vector_stmt = (
        select(Chunk)
        .where(
            Chunk.org_id == org_id,
            distance <= max_distance,
        )
        .options(selectinload(Chunk.document))
        .order_by(distance)
        .limit(limit)
    )
    vector_res = await db.execute(vector_stmt)
    vector_chunks = list(vector_res.scalars().all())

    # 3. Объединяем результаты без дубликатов, не превышая limit.
    seen_ids = {c.id for c in exact_chunks}
    combined = list(exact_chunks)
    for chunk in vector_chunks:
        if len(combined) >= limit:
            break
        if chunk.id not in seen_ids:
            seen_ids.add(chunk.id)
            combined.append(chunk)

    return combined
