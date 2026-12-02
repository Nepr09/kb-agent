import pytest_asyncio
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
    poolclass=NullPool
)
TestingSessionLocal = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

@pytest_asyncio.fixture(scope="session", loop_scope="session", autouse=True)
async def setup_db():
    """Фикстура уровня сессии: создает таблицы в ТЕСТОВОЙ базе перед тестами и удаляет после."""
    async with test_engine.begin() as conn:
        # Включаем pgvector в тестовой базе (обязательно!)
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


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