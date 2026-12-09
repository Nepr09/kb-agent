FROM python:3.11-slim

# Не пишем .pyc и не буферизуем stdout — корректные логи и меньше мусора в контейнере.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# Dev-зависимости (pytest и т.п.) ставятся только при сборке с INSTALL_DEV=true.
ARG INSTALL_DEV=false

# Устанавливаем системные зависимости.
# antiword — чтение legacy .doc; tesseract+poppler — OCR сканированных PDF.
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    curl \
    antiword \
    tesseract-ocr \
    tesseract-ocr-rus \
    poppler-utils \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Сначала копируем только requirements (для кэширования слоев)
COPY requirements.txt requirements-dev.txt ./
RUN pip install -r requirements.txt \
    && if [ "$INSTALL_DEV" = "true" ]; then pip install -r requirements-dev.txt; fi

# Копируем весь остальной код
COPY . .

# Запускаем приложение не от root
RUN useradd --create-home --uid 1000 appuser \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/health || exit 1

# В образе не используем --reload (это только для локальной разработки)
CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
