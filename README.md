# KB-Agent — ИИ-ассистент по базе знаний компании

[![CI](https://github.com/OWNER/REPO/actions/workflows/ci.yml/badge.svg)](https://github.com/OWNER/REPO/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3.11-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-0.166-009688)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16%20%2B%20pgvector-4169E1)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)

Многопользовательский RAG-ассистент с агентным циклом на локальной LLM (Ollama).
Отвечает на вопросы сотрудников строго по документам организации, умеет выполнять
Text-to-SQL запросы к таблице сотрудников, ведёт историю диалога и аудит действий агента.

Каждая организация (tenant) изолирована: пользователи, документы, чанки, сотрудники,
история и аудит-логи привязаны к `org_id`.

---

## Содержание

- [Возможности](#возможности)
- [Архитектура](#архитектура)
- [Технологии](#технологии)
- [Структура проекта](#структура-проекта)
- [Быстрый старт (Docker)](#быстрый-старт-docker)
- [Локальный запуск без Docker](#локальный-запуск-без-docker)
- [Переменные окружения](#переменные-окружения)
- [Миграции БД](#миграции-бд)
- [API](#api)
- [Лимиты и безопасность](#лимиты-и-безопасность)
- [Тесты и линтер](#тесты-и-линтер)
- [Оценка качества (Evals)](#оценка-качества-evals)
- [CI](#ci)
- [Участие в разработке](#участие-в-разработке)

---

## Возможности

- **RAG-поиск по документам организации.** Загрузка `.txt`, `.md`, `.pdf`, `.docx`, `.doc`
  (для `.doc` нужен `antiword`; сканированные PDF без текстового слоя распознаются через
  OCR: `tesseract` + `poppler`), нарезка на чанки с перекрытием, эмбеддинги через Ollama
  и гибридный поиск: точные совпадения (`ILIKE`) + семантический поиск по косинусному
  расстоянию (`pgvector`) с ранжированием через RRF.
- **Агентный цикл с инструментами (Tool Calling).** LLM сама выбирает инструмент:
  - `search_documents` — поиск по базе знаний;
  - `query_sql` — Text-to-SQL (только `SELECT` к таблице `employees`);
  - `calculator` — безопасный калькулятор без `eval`;
  - `get_document_info` — метаданные документа.
- **Память диалога.** Краткосрочная история сообщений в БД (`chat_messages`) и заготовка
  долгосрочной памяти (`user_facts`).
- **Аудит.** Каждый запрос фиксируется в `audit_log`: вопрос, использованные инструменты,
  число шагов, ответ и флаги подозрительного ввода.
- **Мультитенантность и роли.** Регистрация создаёт новую организацию, первый пользователь
  становится администратором. Доступ к документам и аудиту — только у админа своей организации.
- **JWT-аутентификация** (`/auth/register`, `/auth/login`, `/auth/me`), пароли — `bcrypt`.
- **Веб-интерфейс чата** (`/`) и OpenAPI-документация (`/docs`).
- **Защита от Prompt Injection**: эвристический анализатор ввода и результатов инструментов.
- **Rate limiting** и ограничение длины вопроса.

---

## Архитектура

```
            ┌──────────────┐      HTTP/JWT      ┌──────────────────────────┐
 Браузер ──▶│  FastAPI     │───────────────────▶│  Auth / Chat / Admin API │
 (index.html)│  app.api     │                    └────────────┬─────────────┘
            └──────────────┘                                 │
                                                   ┌─────────▼─────────┐
                                                   │  Agent loop       │
                                                   │  (tool calling)   │
                                                   └───┬───────────┬───┘
                                          ┌────────────┘           └─────────────┐
                                    ┌─────▼─────┐                          ┌──────▼──────┐
                                    │ RAG       │                          │ Text-to-SQL │
                                    │ ingest /  │                          │ (read-only) │
                                    │ search    │                          └──────┬──────┘
                                    └─────┬─────┘                                 │
                                          │        ┌──────────────┐               │
                                          └───────▶│ PostgreSQL   │◀──────────────┘
                                                   │ + pgvector   │
                                                   └──────────────┘
                                          Ollama (LLM + embeddings)
```

Ключевые модули:

| Модуль | Назначение |
|---|---|
| [`app/api/main.py`](app/api/main.py:1) | точка входа FastAPI, `/health`, отдача UI |
| [`app/api/auth.py`](app/api/auth.py:1) | регистрация, логин, `get_current_user` |
| [`app/api/chat.py`](app/api/chat.py:1) | эндпоинт чата, лимиты |
| [`app/api/admin.py`](app/api/admin.py:1) | загрузка документов, аудит |
| [`app/agent/loop.py`](app/agent/loop.py:1) | агентный цикл, системный промпт, таймауты |
| [`app/agent/tools.py`](app/agent/tools.py:1) | инструменты, валидатор SQL, калькулятор |
| [`app/agent/memory.py`](app/agent/memory.py:1) | история, аудит, детектор инъекций |
| [`app/rag/ingest.py`](app/rag/ingest.py:1) | нарезка, эмбеддинги, парсинг сотрудников |
| [`app/rag/search.py`](app/rag/search.py:1) | гибридный поиск чанков |
| [`app/db/models.py`](app/db/models.py:1) | модели SQLAlchemy |
| [`app/core/config.py`](app/core/config.py:1) | настройки из `.env` |
| [`app/core/limits.py`](app/core/limits.py:1) | rate limit и длина вопроса |

---

## Технологии

- **Python 3.11**, **FastAPI**, **Uvicorn**
- **SQLAlchemy 2.0 (async)** + **asyncpg**, **Alembic**
- **PostgreSQL 16** + **pgvector** (эмбеддинги, размерность 1024)
- **Ollama** — локальные LLM и эмбеддинги (`qwen2.5:7b`, `bge-m3` по умолчанию)
- **PyJWT**, **bcrypt**
- **pytest**, **pytest-asyncio**, **httpx**, **ruff**
- **Docker / Docker Compose**

---

## Структура проекта

```
kb-agent/
├── app/
│   ├── api/            # FastAPI-роутеры: auth, chat, admin, main
│   ├── agent/          # агентный цикл, инструменты, память
│   ├── core/           # конфигурация, безопасность, лимиты
│   ├── db/             # модели и сессии SQLAlchemy
│   ├── rag/            # ingest и поиск
│   └── schemas.py      # Pydantic-схемы
├── evals/              # вопросы, документы и скрипт оценки качества
├── migrations/         # Alembic-миграции
├── templates/index.html# веб-интерфейс чата
├── tests/              # pytest-тесты
├── Dockerfile
├── docker-compose.yml
├── alembic.ini
├── pytest.ini
├── requirements.txt
└── .env.example
```

---

## Быстрый старт (Docker)

### 1. Требования

- Docker и Docker Compose
- [Ollama](https://ollama.com/) на хост-машине

### 2. Загрузите модели в Ollama

```bash
ollama pull qwen2.5:7b
ollama pull bge-m3
```

Убедитесь, что Ollama слушает порт `11434` (по умолчанию) и доступна из контейнера
по адресу `http://host.docker.internal:11434`.

### 3. Подготовьте `.env`

Windows (cmd):

```cmd
copy .env.example .env
```

Linux/macOS:

```bash
cp .env.example .env
```

При необходимости измените значения (особенно `SECRET_KEY`).

### 4. Запустите приложение

Для локальной разработки (автоматически подхватывается `docker-compose.override.yml`
с `--reload`, монтированием кода и портами БД/Redis):

```bash
docker compose up --build
```

Для production используйте только базовый compose — в нём нет `--reload`,
монтирования исходников и публикации портов PostgreSQL/Redis наружу:

```bash
docker compose -f docker-compose.yml up -d --build
```

### 5. Примените миграции

```bash
docker compose exec app alembic upgrade head
```

### 6. Откройте интерфейс

- Чат: <http://localhost:8000/>
- Swagger: <http://localhost:8000/docs>
- Health-check: <http://localhost:8000/health>

Зарегистрируйте первого пользователя — он станет администратором своей организации
и сможет загружать документы через `POST /admin/documents` (или через API-клиент).

---

## Локальный запуск без Docker

1. Установите зависимости:

   ```bash
   python -m venv venv
   venv\Scripts\activate        # Windows
   # source venv/bin/activate   # Linux/macOS
   pip install -r requirements.txt
   ```

2. Поднимите PostgreSQL с расширением `pgvector` (можно взять образ `pgvector/pgvector:pg16`).

3. Создайте `.env` и укажите `POSTGRES_HOST=localhost`, `OLLAMA_BASE_URL=http://localhost:11434`.

4. Примените миграции и запустите сервер:

   ```bash
   alembic upgrade head
   uvicorn app.api.main:app --host 0.0.0.0 --port 8000 --reload
   ```

---

## Переменные окружения

Полный список — в [`.env.example`](.env.example:1).

| Переменная | Обязательна | По умолчанию | Описание |
|---|---|---|---|
| `POSTGRES_USER` | да | — | пользователь PostgreSQL |
| `POSTGRES_PASSWORD` | да | — | пароль PostgreSQL |
| `POSTGRES_DB` | да | — | имя основной БД |
| `POSTGRES_TEST_DB` | нет | `kb_db_test` | БД для тестов |
| `POSTGRES_HOST` | нет | `db` | хост БД |
| `POSTGRES_PORT` | нет | `5432` | порт БД |
| `SQL_QUERY_DATABASE_URL` | нет | — | отдельное read-only подключение для Text-to-SQL |
| `SECRET_KEY` | да | — | ключ подписи JWT (в production ≥ 32 символов) |
| `ALGORITHM` | нет | `HS256` | алгоритм JWT |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | нет | `30` | время жизни токена |
| `APP_NAME` | нет | `kb-agent` | название приложения |
| `ENVIRONMENT` | нет | `development` | `development` / `production` / `test` |
| `OLLAMA_BASE_URL` | да | — | адрес Ollama |
| `EMBEDDING_MODEL` | да | — | модель эмбеддингов |
| `LLM_MODEL` | да | — | языковая модель |

> При `ENVIRONMENT=production` приложение не запустится с пустым, коротким или
> «заглушечным» `SECRET_KEY`.

---

## Миграции БД

```bash
alembic upgrade head            # применить миграции
alembic revision --autogenerate -m "описание"  # создать новую миграцию
alembic downgrade -1            # откатить последнюю
```

В Docker:

```bash
docker compose exec app alembic upgrade head
```

Примечание: тесты не используют миграции — они создают схему из моделей
(см. [`tests/conftest.py`](tests/conftest.py:20)), включая расширение `vector`.

---

## API

Интерактивная документация — `/docs`.

### Аутентификация

| Метод | Путь | Описание |
|---|---|---|
| `POST` | `/auth/register` | регистрация; создаёт организацию, первый пользователь — админ |
| `POST` | `/auth/login` | OAuth2 password flow, возвращает `access_token` и refresh-токен |
| `POST` | `/auth/refresh` | обмен refresh-токена на новую пару токенов (с ротацией) |
| `POST` | `/auth/logout` | отзыв refresh-токена |
| `GET` | `/auth/me` | данные текущего пользователя |

Пример регистрации:

```bash
curl -X POST http://localhost:8000/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email":"admin@company.com","password":"strong_password","org_name":"My Company"}'
```

Пример логина:

```bash
curl -X POST http://localhost:8000/auth/login \
  -d "username=admin@company.com&password=strong_password"
```

### Чат

| Метод | Путь | Описание |
|---|---|---|
| `POST` | `/chat/` | задать вопрос агенту |

```bash
curl -X POST http://localhost:8000/chat/ \
  -H "Authorization: Bearer <TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"question":"Сколько дней отпуска у Петрова?","session_id":null}'
```

Ответ:

```json
{
  "answer": "Согласно документу 'employees.txt', ...",
  "session_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
  "sources": []
}
```

Передайте `session_id` из ответа в следующем запросе, чтобы сохранить контекст диалога.

### Администрирование

| Метод | Путь | Описание |
|---|---|---|
| `POST` | `/admin/documents` | загрузка документа `.txt`/`.md`/`.pdf`/`.docx`/`.doc` (только админ) |
| `GET` | `/admin/documents` | список документов организации (только админ) |
| `DELETE` | `/admin/documents/{id}` | удаление документа и его чанков (только админ) |
| `POST` | `/admin/documents/{id}/reindex` | переиндексация документа (только админ) |
| `GET` | `/admin/audit` | записи аудита организации с пагинацией (только админ) |

```bash
curl -X POST http://localhost:8000/admin/documents \
  -H "Authorization: Bearer <TOKEN>" \
  -F "file=@hr_vacation_policy.txt"
```

### Служебные

| Метод | Путь | Описание |
|---|---|---|
| `GET` | `/health` | проверка приложения и доступности БД |
| `GET` | `/` | веб-интерфейс чата |

---

## Лимиты и безопасность

**Ограничения:**

- `10` запросов в минуту на пользователя к `/chat/` (`429` при превышении);
- логин: `5` попыток в минуту на `IP+email` и `20` на IP; регистрация — `5` в минуту на IP;
- загрузка/переиндексация документов — `10` в минуту на пользователя;
- длина вопроса — до `1000` символов; тело запроса — до `12 МБ`;
- загрузка документов: `.txt`, `.md`, `.pdf`, `.docx`, `.doc`, до `10 МБ`;
  для `.txt`/`.md` поддерживаются кодировки UTF-8 и CP1251;
- разбор файла ограничен по времени (`20` с) и защищён от decompression-бомб;
- агентный цикл: до `5` шагов и таймаут `60` секунд;
- имя загружаемого файла санитизируется.

**Меры защиты:**

- JWT-аутентификация и хеширование паролей `bcrypt` (пароль 8–72 байта);
- короткоживущие access-токены (30 мин) и refresh-токены с ротацией и отзывом
  при выходе (в БД хранится только SHA-256 хэш refresh-токена);
- изоляция данных по `org_id` на уровне всех запросов к БД;
- регистрация не позволяет присоединиться к существующей организации по имени;
- Text-to-SQL: разрешён только `SELECT`, только таблица `employees`, белый список
  ключевых слов/функций/колонок, автоматическая подстановка фильтра `org_id`
  (в том числе для кавычечных идентификаторов `"employees"`);
  рекомендуется отдельная read-only роль через `SQL_QUERY_DATABASE_URL`;
- rate limit распределённый через Redis (пароль задаётся `REDIS_PASSWORD`),
  с fallback в память при недоступности Redis;
- калькулятор реализован на `ast` без `eval`, с ограничениями на степень и величину чисел;
- детектор Prompt Injection: ключевые фразы, подмена разделителей, Base64-пейлоады,
  аномальная доля спецсимволов, чрезмерная длина;
- контейнер запускается от непривилегированного пользователя;
- `SECRET_KEY` валидируется в production.

---

## Тесты и линтер

Тесты используют отдельную БД (`POSTGRES_TEST_DB`), PostgreSQL с `pgvector`,
и не требуют реальной Ollama (внешние вызовы мокируются).

```bash
# из корня проекта, при доступной БД
pytest tests/ -v

# линтер
pip install ruff==0.17.6
ruff check app tests evals
```

Файлы тестов: [`tests/test_auth.py`](tests/test_auth.py:1), [`tests/test_rag.py`](tests/test_rag.py:1),
[`tests/test_security.py`](tests/test_security.py:1), [`tests/test_sql_validator.py`](tests/test_sql_validator.py:1),
[`tests/test_extract.py`](tests/test_extract.py:1), [`tests/test_p1.py`](tests/test_p1.py:1),
[`tests/test_agent_messages.py`](tests/test_agent_messages.py:1).

---

## Оценка качества (Evals)

Скрипт [`evals/run_evals.py`](evals/run_evals.py:1) регистрирует тестового пользователя,
загружает документы из `evals/docs/`, прогоняет вопросы из `evals/questions.json`
и формирует отчёт с метриками:

- точность по фактам;
- точность указания источника;
- честность отказов (корректный отказ при отсутствии ответа);
- среднее время ответа.

Запуск изнутри контейнера (скрипт обращается к `http://app:8000`):

```bash
docker compose exec app python evals/run_evals.py
```

Результаты сохраняются в `evals/results.md`.

---

## CI

GitHub Actions ([`.github/workflows/ci.yml`](.github/workflows/ci.yml:1)) на push/PR в `main`/`master`:

1. поднимает `pgvector/pgvector:pg16` как сервис;
2. устанавливает зависимости и `ruff`;
3. запускает `ruff check app tests evals`;
4. запускает `pytest tests/ -v` с переменными окружения CI.

---

## Участие в разработке

- Правила и настройка окружения — [CONTRIBUTING.md](CONTRIBUTING.md).
- Политика безопасности и порядок сообщения об уязвимостях — [SECURITY.md](SECURITY.md).

---

## Лицензия

Проект распространяется под лицензией **MIT** — см. файл [`LICENSE`](LICENSE:1).
