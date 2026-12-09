import uuid
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.core import limits
from app.db.models import AuditLog

PASSWORD = "password123"


async def _register_and_login(client, email: str, org_name: str) -> dict[str, str]:
    await client.post(
        "/auth/register",
        json={"email": email, "password": PASSWORD, "org_name": org_name},
    )
    res = await client.post(
        "/auth/login", data={"username": email, "password": PASSWORD}
    )
    token = res.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def mock_embeddings(mocker):
    """Подменяет эмбеддинги Ollama, чтобы не ходить в реальную модель."""
    embeddings = mocker.patch("ollama.AsyncClient.embeddings", new_callable=AsyncMock)
    embeddings.return_value = {"embedding": [0.1] * 1024}
    return embeddings


@pytest.mark.asyncio
async def test_login_sets_httponly_cookie(client):
    await client.post(
        "/auth/register",
        json={"email": "cookie@test.com", "password": PASSWORD, "org_name": "Cookie Org"},
    )
    res = await client.post(
        "/auth/login",
        data={"username": "cookie@test.com", "password": PASSWORD},
    )
    assert res.status_code == 200
    set_cookie = res.headers.get("set-cookie", "").lower()
    assert "access_token=" in set_cookie
    assert "httponly" in set_cookie


@pytest.mark.asyncio
async def test_me_with_cookie_only_and_logout(client):
    await client.post(
        "/auth/register",
        json={"email": "cookie2@test.com", "password": PASSWORD, "org_name": "Cookie Org 2"},
    )
    await client.post(
        "/auth/login",
        data={"username": "cookie2@test.com", "password": PASSWORD},
    )

    # httpx сохраняет cookie из ответа логина — запрос без заголовка должен пройти.
    me = await client.get("/auth/me")
    assert me.status_code == 200
    assert me.json()["email"] == "cookie2@test.com"

    logout = await client.post("/auth/logout")
    assert logout.status_code == 200

    me_after = await client.get("/auth/me")
    assert me_after.status_code == 401


def test_rate_limit_in_memory_blocks_after_limit():
    user_id = f"unit-{uuid.uuid4()}"
    for _ in range(limits.RATE_LIMIT_MAX_REQUESTS):
        limits._check_rate_limit_in_memory(user_id)

    with pytest.raises(HTTPException) as exc:
        limits._check_rate_limit_in_memory(user_id)
    assert exc.value.status_code == 429


@pytest.mark.asyncio
async def test_documents_list_delete_reindex_and_isolation(client, mock_embeddings):
    headers_a = await _register_and_login(client, "a@docs.com", "Docs Org A")
    headers_b = await _register_and_login(client, "b@docs.com", "Docs Org B")

    upload = await client.post(
        "/admin/documents",
        headers=headers_a,
        files={"file": ("a.txt", "Секретный документ А", "text/plain")},
    )
    assert upload.status_code == 200
    doc_id = upload.json()["document_id"]

    # Список виден только своей организации.
    list_a = await client.get("/admin/documents", headers=headers_a)
    assert list_a.status_code == 200
    assert any(d["id"] == doc_id for d in list_a.json())

    list_b = await client.get("/admin/documents", headers=headers_b)
    assert list_b.status_code == 200
    assert list_b.json() == []

    # Чужой документ удалить нельзя.
    del_foreign = await client.delete(f"/admin/documents/{doc_id}", headers=headers_b)
    assert del_foreign.status_code == 404

    # Переиндексация пересчитывает эмбеддинги.
    reindex = await client.post(
        f"/admin/documents/{doc_id}/reindex", headers=headers_a
    )
    assert reindex.status_code == 200
    assert reindex.json()["chunks"] >= 1

    del_own = await client.delete(f"/admin/documents/{doc_id}", headers=headers_a)
    assert del_own.status_code == 200
    assert (await client.get("/admin/documents", headers=headers_a)).json() == []


@pytest.mark.asyncio
async def test_audit_pagination(client, db):
    headers = await _register_and_login(client, "audit@test.com", "Audit Org")
    me = (await client.get("/auth/me", headers=headers)).json()

    for index in range(3):
        db.add(
            AuditLog(
                org_id=uuid.UUID(me["org_id"]),
                user_id=uuid.UUID(me["id"]),
                question=f"q{index}",
                tools_used=[],
                steps=1,
                result="r",
                suspicious_flags={},
            )
        )
    await db.commit()

    res = await client.get("/admin/audit?limit=2&offset=0", headers=headers)
    assert res.status_code == 200
    assert len(res.json()) == 2


async def _login(client, email: str) -> None:
    await client.post(
        "/auth/register",
        json={"email": email, "password": PASSWORD, "org_name": f"Org {email}"},
    )
    await client.post("/auth/login", data={"username": email, "password": PASSWORD})


@pytest.mark.asyncio
async def test_login_sets_refresh_cookie(client):
    res = await client.post(
        "/auth/register",
        json={"email": "ref@test.com", "password": PASSWORD, "org_name": "Ref Org"},
    )
    assert res.status_code == 200
    login = await client.post(
        "/auth/login",
        data={"username": "ref@test.com", "password": PASSWORD},
    )
    set_cookie = login.headers.get("set-cookie", "").lower()
    assert "refresh_token=" in set_cookie
    assert "httponly" in set_cookie


@pytest.mark.asyncio
async def test_refresh_rotates_and_revokes_old_token(client):
    await _login(client, "rotate@test.com")
    old_refresh = client.cookies.get("refresh_token")
    assert old_refresh

    refreshed = await client.post("/auth/refresh")
    assert refreshed.status_code == 200
    assert "access_token" in refreshed.json()

    # Старый refresh-токен после ротации должен быть отозван.
    client.cookies.clear()
    client.cookies.set("refresh_token", old_refresh, domain="test", path="/auth")
    reuse = await client.post("/auth/refresh")
    assert reuse.status_code == 401


@pytest.mark.asyncio
async def test_logout_revokes_refresh_token(client):
    await _login(client, "logout@test.com")
    refresh_value = client.cookies.get("refresh_token")
    assert refresh_value

    logout = await client.post("/auth/logout")
    assert logout.status_code == 200

    client.cookies.clear()
    client.cookies.set("refresh_token", refresh_value, domain="test", path="/auth")
    reuse = await client.post("/auth/refresh")
    assert reuse.status_code == 401
