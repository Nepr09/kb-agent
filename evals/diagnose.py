"""Диагностика (Вариант E): проверяем audit_log и дубликаты документов.

Запуск внутри контейнера:
    docker compose exec -T app python evals/diagnose.py
"""
import asyncio
import json

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import settings
from app.db.models import AuditLog, Chunk, Document, Organization, User


async def main() -> None:
    engine = create_async_engine(settings.database_url, echo=False, pool_pre_ping=True)
    session_maker = async_sessionmaker(engine, expire_on_commit=False)

    async with session_maker() as db:
        print("=== Объём данных ===")
        for model, name in (
            (Organization, "organizations"),
            (User, "users"),
            (Document, "documents"),
            (Chunk, "chunks"),
        ):
            count = (await db.execute(select(func.count()).select_from(model))).scalar()
            print(f"{name}: {count}")

        print("\n=== Дубликаты документов (org_id, filename, count) ===")
        dup_rows = (
            await db.execute(
                text(
                    """
                    SELECT org_id, filename, count(*) AS cnt
                    FROM documents
                    GROUP BY org_id, filename
                    ORDER BY cnt DESC
                    LIMIT 20
                    """
                )
            )
        ).all()
        for org_id, filename, cnt in dup_rows:
            print(f"  {org_id} | {filename} | {cnt}")

        print("\n=== Пользователи и организации ===")
        user_rows = (
            await db.execute(
                text("SELECT email, org_id, is_admin FROM users ORDER BY email")
            )
        ).all()
        for email, org_id, is_admin in user_rows:
            print(f"  {email} | org={org_id} | admin={is_admin}")

        print("\n=== Последние 30 аудит-логов ===")
        logs = list(
            (
                await db.execute(
                    select(AuditLog).order_by(AuditLog.created_at.desc()).limit(30)
                )
            )
            .scalars()
            .all()
        )
        # Печатаем в хронологическом порядке (старые -> новые).
        for log in reversed(logs):
            tools = [t.get("tool") for t in (log.tools_used or [])]
            answer = (log.result or "").replace("\n", " ")[:90]
            print(
                json.dumps(
                    {
                        "q": log.question,
                        "tools": tools,
                        "steps": log.steps,
                        "answer": answer,
                    },
                    ensure_ascii=False,
                )
            )

        total = len(logs)
        with_tools = sum(1 for log in logs if log.tools_used)
        refused = sum(
            1 for log in logs if "не нашёл" in (log.result or "").lower()
        )
        print("\n=== Сводка ===")
        print(f"Всего логов: {total}")
        print(f"С вызовом инструментов: {with_tools}/{total}")
        print(f"Ответов-отказов: {refused}/{total}")

        # Разбивка: у отказов был ли вызов search_documents.
        refused_with_search = sum(
            1
            for log in logs
            if "не нашёл" in (log.result or "").lower()
            and any(t.get("tool") == "search_documents" for t in (log.tools_used or []))
        )
        refused_without_tools = sum(
            1
            for log in logs
            if "не нашёл" in (log.result or "").lower() and not log.tools_used
        )
        print(f"Отказов БЕЗ вызова инструментов: {refused_without_tools}")
        print(f"Отказов ПОСЛЕ search_documents: {refused_with_search}")

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
