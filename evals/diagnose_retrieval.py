"""Проверка качества retrieval напрямую, без LLM.

Запуск внутри контейнера:
    docker compose exec -T -e PYTHONPATH=/app app python evals/diagnose_retrieval.py
"""
import asyncio

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import settings
from app.db.models import User
from app.rag.search import search_similar_chunks

QUESTIONS = [
    "Сколько календарных дней составляет ежегодный оплачиваемый отпуск?",
    "За сколько дней до начала отдыха нужно подавать заявление на отпуск?",
    "Оплачивается ли больничный лист?",
    "Как называется наш продукт?",
    "В какое время работает техническая поддержка?",
    "По какому номеру звонить в IT-отдел?",
]


async def main() -> None:
    engine = create_async_engine(settings.database_url, echo=False)
    session_maker = async_sessionmaker(engine, expire_on_commit=False)

    async with session_maker() as db:
        org_id = (
            await db.execute(
                select(User.org_id).where(User.email == "eval_user@company.com")
            )
        ).scalar_one()

        for question in QUESTIONS:
            chunks = await search_similar_chunks(
                db=db, org_id=org_id, query=question, limit=3
            )
            print(f"Q: {question}")
            if not chunks:
                print("   <пусто>")
            for chunk in chunks:
                text = chunk.text.replace("\n", " ")[:90]
                print(f"   - {chunk.document.filename}: {text}")
            print()

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
