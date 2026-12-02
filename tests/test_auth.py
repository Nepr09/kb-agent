import jwt
import pytest
import pytest_asyncio

from app.core.config import settings

USER_EMAIL = "test@example.com"
USER_PASSWORD = "strongpassword123"
ORG_NAME = "Test Org"


async def _register(client, email: str = USER_EMAIL, org_name: str = ORG_NAME):
    return await client.post("/auth/register", json={
        "email": email,
        "password": USER_PASSWORD,
        "org_name": org_name,
    })


@pytest_asyncio.fixture
async def registered_user(client):
    """Создает пользователя для теста (тесты больше не зависят от порядка)."""
    response = await _register(client)
    assert response.status_code == 200, response.text
    return {"email": USER_EMAIL, "password": USER_PASSWORD}


@pytest.mark.asyncio
async def test_register_user(client):
    response = await _register(client)
    assert response.status_code == 200
    data = response.json()
    assert data["email"] == USER_EMAIL
    assert "id" in data
    assert "org_id" in data


@pytest.mark.asyncio
async def test_register_duplicate_email(client):
    assert (await _register(client)).status_code == 200

    # Пытаемся зарегистрировать того же юзера еще раз (должна быть ошибка 400)
    response = await _register(client)
    assert response.status_code == 400
    assert response.json()["detail"] == "User with this email already exists"


@pytest.mark.asyncio
async def test_register_email_is_case_insensitive(client):
    assert (await _register(client)).status_code == 200

    response = await _register(client, email="TEST@Example.com")
    assert response.status_code == 400


@pytest.mark.asyncio
async def test_login_success(client, registered_user):
    response = await client.post("/auth/login", data={
        "username": registered_user["email"],
        "password": registered_user["password"],
    })
    assert response.status_code == 200
    assert "access_token" in response.json()


@pytest.mark.asyncio
async def test_get_me_unauthorized(client):
    # Запрос без токена должен вернуть 401
    response = await client.get("/auth/me")
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_get_me_authorized(client, registered_user):
    # 1. Логинимся, чтобы получить токен
    login_response = await client.post("/auth/login", data={
        "username": registered_user["email"],
        "password": registered_user["password"],
    })
    token = login_response.json()["access_token"]

    # 2. Делаем запрос с токеном
    response = await client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert response.json()["email"] == USER_EMAIL


@pytest.mark.asyncio
async def test_get_me_with_malformed_token(client):
    response = await client.get(
        "/auth/me", headers={"Authorization": "Bearer not-a-real-token"}
    )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_get_me_with_non_uuid_subject(client):
    # Валидная подпись, но "sub" не UUID: раньше это давало 500 вместо 401.
    token = jwt.encode(
        {"sub": "not-a-uuid"},
        settings.SECRET_KEY,
        algorithm=settings.ALGORITHM,
    )
    response = await client.get(
        "/auth/me", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 401
