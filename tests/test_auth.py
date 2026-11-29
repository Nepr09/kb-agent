import pytest


@pytest.mark.asyncio
async def test_register_user(client):
    response = await client.post("/auth/register", json={
        "email": "test@example.com",
        "password": "strongpassword123",
        "org_name": "Test Org"
    })
    assert response.status_code == 200
    data = response.json()
    assert data["email"] == "test@example.com"
    assert "id" in data
    assert "org_id" in data

@pytest.mark.asyncio
async def test_register_duplicate_email(client):
    # Пытаемся зарегистрировать того же юзера еще раз (должна быть ошибка 400)
    response = await client.post("/auth/register", json={
        "email": "test@example.com",
        "password": "strongpassword123",
        "org_name": "Test Org"
    })
    assert response.status_code == 400
    assert response.json()["detail"] == "User with this email already exists"

@pytest.mark.asyncio
async def test_login_success(client):
    response = await client.post("/auth/login", data={
        "username": "test@example.com",
        "password": "strongpassword123"
    })
    assert response.status_code == 200
    assert "access_token" in response.json()

@pytest.mark.asyncio
async def test_get_me_unauthorized(client):
    # Запрос без токена должен вернуть 401
    response = await client.get("/auth/me")
    assert response.status_code == 401

@pytest.mark.asyncio
async def test_get_me_authorized(client):
    # 1. Логинимся, чтобы получить токен
    login_response = await client.post("/auth/login", data={
        "username": "test@example.com",
        "password": "strongpassword123"
    })
    token = login_response.json()["access_token"]

    # 2. Делаем запрос с токеном
    response = await client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert response.json()["email"] == "test@example.com"