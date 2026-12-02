from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import text

from app.api import admin, auth, chat
from app.core.config import settings
from app.db.session import async_session_maker

app = FastAPI(title=settings.APP_NAME)

# Подключаем шаблоны (папка templates в корне проекта)
templates = Jinja2Templates(directory="templates")

app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(chat.router)

@app.get("/health", tags=["Health"])
async def health_check():
    """Проверка живости приложения и доступности БД (для Docker/K8s)."""
    try:
        async with async_session_maker() as session:
            await session.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - health-check должен отвечать, а не падать
        raise HTTPException(status_code=503, detail="Database is unavailable") from exc
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
async def read_root(request: Request):
    # Возвращаем HTML-файл
    return templates.TemplateResponse(request=request, name="index.html")