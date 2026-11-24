import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.pool import NullPool

from app.api.main import app
from app.db.session import get_db
from app.db.models import Base
from app.core.config import settings

# 1. Используем NullPool, чтобы избежать конфликтов event loop между тестами
test_engine = create_async_engine(
    settings.database_url,
    echo=False,
    poolclass=NullPool
)
TestingSessionLocal = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)

# 2. Явно указываем loop_scope="session", чтобы фикстура работала в общем цикле
@pytest_asyncio.fixture(scope="session", loop_scope="session", autouse=True)
async def setup_db():
    """Фикстура уровня сессии: создает таблицы перед тестами и удаляет после."""
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)

@pytest_asyncio.fixture
async def db():
    """Фикстура для получения тестовой сессии БД."""
    async with TestingSessionLocal() as session:
        yield session

@pytest_asyncio.fixture
async def client(db):
    """Фикстура для HTTP-клиента, который ходит прямо в наше приложение."""
    async def override_get_db():
        yield db

    app.dependency_overrides[get_db] = override_get_db
    
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
        
    app.dependency_overrides.clear()