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

# Константа сглаживания Reciprocal Rank Fusion.
RRF_K = 60

# Сколько кандидатов точного поиска брать до ранжирования.
_EXACT_CANDIDATE_MULTIPLIER = 3


def _match_score(text: str, words: list[str]) -> int:
    """Сколько ключевых слов запроса встречается в тексте (для ранжирования)."""
    lowered = text.lower()
    return sum(1 for word in words if word.lower() in lowered)


def _rrf_merge(exact_chunks: list[Chunk], vector_chunks: list[Chunk], limit: int) -> list[Chunk]:
    """Сливает две ранжированные выдачи через Reciprocal Rank Fusion."""
    scores: dict = {}
    by_id: dict = {}

    for rank, chunk in enumerate(exact_chunks):
        scores[chunk.id] = scores.get(chunk.id, 0.0) + 1.0 / (RRF_K + rank + 1)
        by_id[chunk.id] = chunk

    for rank, chunk in enumerate(vector_chunks):
        scores[chunk.id] = scores.get(chunk.id, 0.0) + 1.0 / (RRF_K + rank + 1)
        by_id[chunk.id] = chunk

    ordered = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    return [by_id[chunk_id] for chunk_id, _ in ordered[:limit]]


async def search_similar_chunks(
    db: AsyncSession,
    org_id: str,
    query: str,
    limit: int = 8,
    max_distance: float = MAX_COSINE_DISTANCE,
) -> list[Chunk]:
    """
    Гибридный поиск: точные совпадения ключевых слов (ILIKE) + семантический
    (векторный) поиск. Результаты сливаются через RRF, чтобы ранжирование было
    устойчивым, а не зависело от порядка выдачи БД.
    """
    words = [w for w in re.findall(r"[а-яА-ЯёЁa-zA-Z0-9-]+", query) if len(w) > 2]

    exact_chunks: list[Chunk] = []
    if words:
        conditions = [Chunk.text.ilike(f"%{word}%") for word in words]
        exact_stmt = (
            select(Chunk)
            .where(Chunk.org_id == org_id, or_(*conditions))
            .options(selectinload(Chunk.document))
            .limit(limit * _EXACT_CANDIDATE_MULTIPLIER)
        )
        exact_res = await db.execute(exact_stmt)
        candidates = list(exact_res.scalars().all())
        # Ранжируем по числу совпавших слов, а не по порядку из БД.
        candidates.sort(key=lambda chunk: _match_score(chunk.text, words), reverse=True)
        exact_chunks = candidates[:limit]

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

    # 3. Слияние выдач через RRF без дубликатов.
    return _rrf_merge(exact_chunks, vector_chunks, limit)
