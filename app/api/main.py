from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import text

from app.api import admin, auth, chat
from app.core.config import settings
from app.core.logging import configure_logging
from app.db.session import async_session_maker

configure_logging()

# 10 МБ файл + запас на multipart-обвязку.
MAX_REQUEST_BODY_BYTES = 12 * 1024 * 1024

app = FastAPI(title=settings.APP_NAME)


@app.middleware("http")
async def limit_request_body(request: Request, call_next):
    """Отклоняет слишком большие тела запросов до их чтения (защита от DoS)."""
    if request.method in {"POST", "PUT", "PATCH"}:
        content_length = request.headers.get("content-length")
        if (
            content_length
            and content_length.isdigit()
            and int(content_length) > MAX_REQUEST_BODY_BYTES
        ):
            return JSONResponse(
                status_code=413,
                content={"detail": "Request body is too large"},
            )
    return await call_next(request)

# Подключаем шаблоны (папка templates в корне проекта)
templates = Jinja2Templates(directory="templates")

app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(chat.router)

@app.get("/health", tags=["Health"])
async def health_check():
    """Проверка живости приложения, БД, pgvector и обязательных таблиц."""
    try:
        async with async_session_maker() as session:
            await session.execute(text("SELECT 1"))

            vector_ok = (
                await session.execute(
                    text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
                )
            ).scalar_one_or_none()
            if vector_ok is None:
                raise HTTPException(
                    status_code=503,
                    detail="pgvector extension is not installed",
                )

            missing = []
            for table in ("documents", "chunks", "employees"):
                exists = (
                    await session.execute(
                        text("SELECT to_regclass(:table_name)"),
                        {"table_name": f"public.{table}"},
                    )
                ).scalar_one_or_none()
                if exists is None:
                    missing.append(table)
            if missing:
                raise HTTPException(
                    status_code=503,
                    detail="Database schema is not initialized: " + ", ".join(missing),
                )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Database is unavailable") from exc
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
async def read_root(request: Request):
    # Возвращаем HTML-файл
    return templates.TemplateResponse(request=request, name="index.html")