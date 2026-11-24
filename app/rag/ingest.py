from typing import List
from ollama import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from app.db.models import Document, Chunk
from app.core.config import settings

def split_text(text: str, chunk_size: int = 500, overlap: int = 50) -> List[str]:
    """
    Разбивает текст на чанки с перекрытием.
    chunk_size - количество символов в чанке.
    overlap - количество символов, которые перекрываются с предыдущим чанком.
    """
    chunks = []
    start = 0
    text_length = len(text)

    while start < text_length:
        end = start + chunk_size
        chunk = text[start:end]
        
        # Добавляем чанк, только если в нем есть хоть какой-то текст
        if chunk.strip():
            chunks.append(chunk)
            
        # Сдвигаем начало следующего чанка с учетом перекрытия
        start += chunk_size - overlap

    return chunks

async def ingest_text(db: AsyncSession, org_id: str, filename: str, text: str):
    """
    Обрабатывает текст: режет на чанки, получает эмбеддинги через Ollama,
    сохраняет документ и чанки в БД.
    """
    # 1. Создаем запись о документе в БД
    document = Document(org_id=org_id, filename=filename)
    db.add(document)
    await db.flush() # Получаем document.id, не завершая транзакцию

    # 2. Режем текст на чанки
    text_chunks = split_text(text)  # <--- ВОТ ЭТА СТРОЧКА БЫЛА ПРОПУЩЕНА

    # Инициализируем асинхронный клиент Ollama
    client = AsyncClient(host=settings.OLLAMA_BASE_URL)

    # 3. Для каждого чанка получаем эмбеддинг и создаем запись
    for chunk_text in text_chunks:
        # Получаем эмбеддинг через Ollama (модель bge-m3)
        response = await client.embeddings(
            model=settings.EMBEDDING_MODEL,
            prompt=chunk_text
        )
        embedding = response["embedding"]

        # Создаем чанк в БД
        chunk = Chunk(
            document_id=document.id,
            org_id=org_id,
            text=chunk_text,
            embedding=embedding
        )
        db.add(chunk)

    # Сохраняем всё разом
    await db.commit()
    await db.refresh(document)
    
    return document