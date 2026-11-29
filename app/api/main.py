from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from app.core.config import settings
from app.api import auth, admin, chat

app = FastAPI(title=settings.APP_NAME)

# Подключаем шаблоны (папка templates в корне проекта)
templates = Jinja2Templates(directory="templates")

app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(chat.router)

@app.get("/", response_class=HTMLResponse)
async def read_root(request: Request):
    # Возвращаем HTML-файл
    return templates.TemplateResponse(request=request, name="index.html")