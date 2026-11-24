from fastapi import FastAPI
from app.core.config import settings
from app.api import auth, admin, chat

app = FastAPI(title=settings.APP_NAME)

# Подключаем роутеры
app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(chat.router)  # <-- Подключили роутер чата

@app.get("/")
def read_root():
    return {"message": "Welcome to KB-Agent API", "docs": "/docs"}