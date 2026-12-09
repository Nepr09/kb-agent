import asyncio
import os
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.api.main import app
from app.core.config import settings
from app.db.models import Base
from app.db.session import get_db

# ИСПОЛЬЗУЕМ ТЕСТОВУЮ БАЗУ
test_engine = create_async_engine(
    settings.test_database_url,
    echo=False,
    poolclass=NullPool,
)
TestingSessionLocal = async_sessionmaker(
    bind=test_engine, class_=AsyncSession, expire_on_commit=False
)


@pytest.fixture(autouse=True)
def disable_rate_limits(mocker):
    """
    Отключает rate limit в тестах.

    Тесты шлют много запросов с одного IP, поэтому реальные лимиты
    (регистрация/логин/чат/загрузка) давали бы ложные 429.
    """
    for target in (
        "app.api.auth.check_ip_rate_limit",
        "app.api.auth.check_login_rate_limit",
        "app.api.auth.check_register_rate_limit",
        "app.api.chat.check_rate_limit",
        "app.api.admin.check_upload_rate_limit",
    ):
        mocker.patch(target, new_callable=AsyncMock)


def _run_migrations(action: str) -> None:
    """Синхронно прогоняет Alembic в отдельном потоке (env.py вызывает asyncio.run)."""
    config = Config("alembic.ini")
    if action == "upgrade":
        command.upgrade(config, "head")
    else:
        command.downgrade(config, "base")


async def _drop_schema() -> None:
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.execute(text("DROP TABLE IF EXISTS alembic_version"))


@pytest_asyncio.fixture(scope="session", loop_scope="session", autouse=True)
async def setup_db():
    """
    Создаёт схему тестовой БД через Alembic, а не Base.metadata.create_all.

    Так тесты проверяют реальные миграции и ловят их дрейф относительно моделей.
    """
    await _drop_schema()
    os.environ["ALEMBIC_DATABASE_URL"] = settings.test_database_url
    try:
        await asyncio.to_thread(_run_migrations, "upgrade")
        yield
    finally:
        await asyncio.to_thread(_run_migrations, "downgrade")
        os.environ.pop("ALEMBIC_DATABASE_URL", None)
        await _drop_schema()


@pytest_asyncio.fixture(autouse=True)
async def clean_tables():
    """
    Очищает таблицы после каждого теста.

    Без этого тесты зависели от порядка запуска (например, логин работал
    только если до него выполнился тест регистрации).
    """
    yield
    table_names = ", ".join(f'"{table.name}"' for table in Base.metadata.sorted_tables)
    async with test_engine.begin() as conn:
        await conn.execute(
            text(f"TRUNCATE TABLE {table_names} RESTART IDENTITY CASCADE")
        )


@pytest_asyncio.fixture
async def db():
    async with TestingSessionLocal() as session:
        yield session


@pytest_asyncio.fixture
async def client(db):
    async def override_get_db():
        yield db

    app.dependency_overrides[get_db] = override_get_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac

    app.dependency_overrides.clear()
