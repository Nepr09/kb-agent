# Как внести вклад

Спасибо за интерес к проекту! Ниже — короткий гид по разработке.

## Требования

- Python 3.11
- Docker и Docker Compose
- PostgreSQL 16 + `pgvector` (поднимается через compose)
- [Ollama](https://ollama.com/) для локальных LLM и эмбеддингов

## Настройка окружения

```bash
git clone <url-репозитория>
cd kb-agent
copy .env.example .env      # Windows (cmd)
# cp .env.example .env      # Linux/macOS
docker compose up -d --build
docker compose exec app alembic upgrade head
```

Подробности — в [README.md](README.md).

## Запуск тестов и линтера

```bash
pip install -r requirements-dev.txt
ruff check app tests evals
pytest tests/ -v
```

Тесты используют отдельную БД (`POSTGRES_TEST_DB`) и мокируют вызовы Ollama,
поэтому реальная модель не требуется.

## Стиль кода

- форматирование и линт — `ruff` (конфигурация в [`ruff.toml`](ruff.toml)),
  длина строки 100;
- перед PR убедитесь, что `ruff check app tests evals` проходит без ошибок;
- новые функции и модули покрывайте тестами в `tests/`.

## Сообщения коммитов

Используйте префиксы в стиле Conventional Commits:

- `feat:` — новая функциональность;
- `fix:` — исправление;
- `security:` — исправление уязвимости;
- `docs:` — документация;
- `chore:` — рутина, зависимости, конфиги.

Пример: `fix: block org filter bypass in text-to-sql`.

## Процесс Pull Request

1. Создайте ветку от `master`: `git checkout -b feature/my-change`.
2. Внесите изменения, добавьте тесты, прогоните `ruff` и `pytest`.
3. Убедитесь, что CI «зелёный».
4. Опишите в PR суть, мотивацию и способ проверки изменения.

## Сообщения об уязвимостях

Не открывайте публичный issue — см. [SECURITY.md](SECURITY.md).
