import asyncio
import logging
import re

from ollama import AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import EMBEDDING_DIM, Chunk, Document, Employee

logger = logging.getLogger(__name__)

# Ограничиваем параллелизм эмбеддингов, чтобы не перегружать Ollama.
EMBEDDING_CONCURRENCY = 4

# Защита от DoS через большой PDF/DOCX: ограничиваем объём текста и чанков.
MAX_EXTRACTED_TEXT_LENGTH = 500_000
MAX_CHUNKS_PER_DOCUMENT = 1000


def split_text(text: str, chunk_size: int = 500, overlap: int = 50) -> list[str]:
    """Разбивает текст на чанки с перекрытием для RAG."""
    if chunk_size <= 0 or overlap < 0 or overlap >= chunk_size:
        raise ValueError("Некорректные параметры нарезки текста")
    chunks = []
    start = 0
    text_length = len(text)

    while start < text_length:
        end = start + chunk_size
        chunk = text[start:end]
        if chunk.strip():
            chunks.append(chunk)
        start += chunk_size - overlap
    return chunks


async def _embed_text(
    client: AsyncClient, text: str, semaphore: asyncio.Semaphore
) -> list[float]:
    async with semaphore:
        response = await client.embeddings(
            model=settings.EMBEDDING_MODEL,
            prompt=text,
        )
        embedding = response["embedding"]
        if len(embedding) != EMBEDDING_DIM:
            raise ValueError(
                f"Неверная размерность эмбеддинга: {len(embedding)}, "
                f"ожидается {EMBEDDING_DIM}"
            )
        return embedding

def parse_employees(text: str) -> list[dict]:
    """
    Ищет в тексте строки формата:
    "1. Иванов Иван Иванович | IT-отдел | 28 дней"
    и возвращает список словарей с данными.
    """
    employees = []
    # Регулярное выражение:
    # ^\d+\. - начало строки с цифры и точки
    # \s+([^|]+) - захватывает ФИО до вертикальной черты
    # \s*\|\s*([^|]+) - захватывает отдел
    # \s*\|\s*(\d+) - захватывает число дней
    pattern = re.compile(r'^\d+\.\s+([^|]+)\s*\|\s*([^|]+)\s*\|\s*(\d+)', re.MULTILINE)
    
    for match in pattern.finditer(text):
        full_name = match.group(1).strip()
        department = match.group(2).strip()
        vacation_days = int(match.group(3).strip())
        
        # Берем первую часть ФИО как фамилию для быстрого поиска
        surname = full_name.split()[0]
        
        employees.append({
            "full_name": full_name,
            "surname": surname,
            "department": department,
            "vacation_days": vacation_days
        })
        
    return employees

async def ingest_text(db: AsyncSession, org_id: str, filename: str, text: str):
    """
    Обрабатывает текст: режет на чанки для RAG, парсит табличные данные
    для SQL и сохраняет всё в БД.

    Повторная загрузка файла с тем же именем в той же организации заменяет
    предыдущую версию, чтобы не плодить дубли чанков и сотрудников.
    """
    if len(text) > MAX_EXTRACTED_TEXT_LENGTH:
        raise ValueError(
            f"Текст слишком большой: максимум {MAX_EXTRACTED_TEXT_LENGTH} символов"
        )

    text_chunks = split_text(text)
    if len(text_chunks) > MAX_CHUNKS_PER_DOCUMENT:
        raise ValueError(
            f"Слишком много фрагментов: максимум {MAX_CHUNKS_PER_DOCUMENT}"
        )

    # 1. Удаляем предыдущую версию документа с тем же именем (если есть).
    # Bulk DELETE + ON DELETE CASCADE убирают связанные chunks и employees.
    await db.execute(
        delete(Document).where(
            Document.org_id == org_id,
            Document.filename == filename,
        )
    )
    await db.flush()

    # 2. Создаем запись о документе
    document = Document(org_id=org_id, filename=filename)
    db.add(document)
    await db.flush()  # Получаем document.id

    # 3. Парсим сотрудников и сохраняем в SQL
    employees_data = parse_employees(text)
    if employees_data:
        logger.info("Найдено %d сотрудников в файле %s", len(employees_data), filename)
        for emp in employees_data:
            employee = Employee(
                org_id=org_id,
                document_id=document.id,
                full_name=emp["full_name"],
                surname=emp["surname"],
                department=emp["department"],
                vacation_days=emp["vacation_days"]
            )
            db.add(employee)

    # 4. Получаем эмбеддинги параллельно (с ограничением), иначе большой
    # файл обрабатывается последовательно и очень долго.
    client = AsyncClient(host=settings.OLLAMA_BASE_URL)
    semaphore = asyncio.Semaphore(EMBEDDING_CONCURRENCY)
    embeddings = await asyncio.gather(
        *(_embed_text(client, chunk_text, semaphore) for chunk_text in text_chunks)
    )

    for chunk_text, embedding in zip(text_chunks, embeddings, strict=True):
        db.add(
            Chunk(
                document_id=document.id,
                org_id=org_id,
                text=chunk_text,
                embedding=embedding,
            )
        )

    # Сохраняем всё разом; при ошибке откатываем частично созданный документ.
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    await db.refresh(document)

    return document