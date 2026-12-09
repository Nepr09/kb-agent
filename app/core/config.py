from urllib.parse import quote_plus

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Значения SECRET_KEY, которые нельзя использовать в production.
INSECURE_SECRET_KEYS = {
    "",
    "secret",
    "changeme",
    "super_secret_key_change_me_in_production",
}


class Settings(BaseSettings):
    # App
    APP_NAME: str = "kb-agent"
    ENVIRONMENT: str = "development"

    # Database
    POSTGRES_USER: str
    POSTGRES_PASSWORD: str
    POSTGRES_DB: str
    POSTGRES_TEST_DB: str = "kb_db_test"
    POSTGRES_HOST: str = "db"
    POSTGRES_PORT: int = 5432

    # Отдельное read-only подключение для Text-to-SQL (рекомендуется в проде).
    # Если не задано, используется основное подключение с statement_timeout.
    SQL_QUERY_DATABASE_URL: str | None = None

    # Redis для распределённого rate limit (если не задан — fallback в память).
    REDIS_URL: str | None = None

    # Security
    SECRET_KEY: str
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # Ollama
    OLLAMA_BASE_URL: str
    EMBEDDING_MODEL: str
    LLM_MODEL: str

    # OCR для сканированных PDF (требует tesseract + poppler в системе).
    OCR_ENABLED: bool = True
    OCR_LANGUAGES: str = "rus+eng"
    OCR_MAX_PAGES: int = 10

    def _build_database_url(self, database: str) -> str:
        # quote_plus экранирует спецсимволы (@, :, /) в логине и пароле,
        # иначе DSN ломается на паролях вроде "p@ss:w/rd".
        user = quote_plus(self.POSTGRES_USER)
        password = quote_plus(self.POSTGRES_PASSWORD)
        return (
            f"postgresql+asyncpg://{user}:{password}"
            f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{database}"
        )

    @property
    def database_url(self) -> str:
        # Асинхронный URL для SQLAlchemy + asyncpg (основная база)
        return self._build_database_url(self.POSTGRES_DB)

    @property
    def test_database_url(self) -> str:
        # Асинхронный URL для тестовой базы (используется в conftest.py)
        return self._build_database_url(self.POSTGRES_TEST_DB)

    @model_validator(mode="after")
    def _validate_production_secrets(self) -> "Settings":
        if self.ENVIRONMENT.lower() in {"prod", "production"}:
            if (
                len(self.SECRET_KEY) < 32
                or self.SECRET_KEY in INSECURE_SECRET_KEYS
            ):
                raise ValueError(
                    "SECRET_KEY must be a random value of at least 32 characters "
                    "when ENVIRONMENT=production"
                )
        return self

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

settings = Settings()