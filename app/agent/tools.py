

import ast
import json
import logging
import math
import operator
import re
import uuid
from typing import Any

from ollama import ResponseError
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.config import settings
from app.db.models import Document
from app.rag.search import search_similar_chunks

logger = logging.getLogger(__name__)

# Сколько фрагментов документов отдавать агенту (совпадает с ожиданиями тестов).
SEARCH_RESULT_LIMIT = 3


# 1. СХЕМЫ АРГУМЕНТОВ (Pydantic) для валидации
class SearchArgs(BaseModel):
    query: str = Field(..., max_length=500, description="Поисковый запрос")


class CalculatorArgs(BaseModel):
    expression: str = Field(..., max_length=100, description="Математическое выражение")


class DocumentInfoArgs(BaseModel):
    document_id: str = Field(..., description="UUID документа")


class QuerySQLArgs(BaseModel):
    query: str = Field(..., max_length=1000, description="SQL-запрос (только SELECT) к таблице employees")


# 2. ОПИСАНИЕ ИНСТРУМЕНТОВ ДЛЯ OLLAMA
TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "search_documents",
            "description": "Поиск информации в текстовых документах компании. Используй для поиска фактов, правил, регламентов.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Поисковый запрос (ключевые слова)"}
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calculator",
            "description": "Вычисление математических выражений. Используй для арифметических расчетов.",
            "parameters": {
                "type": "object",
                "properties": {
                    "expression": {"type": "string", "description": "Выражение, например '2 + 2 * 10'"}
                },
                "required": ["expression"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_document_info",
            "description": "Получение метаданных (имя, дата) документа по его ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "document_id": {"type": "string", "description": "UUID документа"}
                },
                "required": ["document_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_sql",
            "description": "Выполняет SQL-запрос (только SELECT) к таблице employees (сотрудники). Используй для любых вопросов о сотрудниках: количество (count), список, отдел, дни отпуска, суммы и средние. Колонки: full_name, surname, department, vacation_days.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "SQL-запрос SELECT к таблице employees",
                    }
                },
                "required": ["query"],
            },
        },
    },
]

# 3. БЕЗОПАСНЫЙ КАЛЬКУЛЯТОР (Без eval)
ALLOWED_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
    ast.Mod: operator.mod,
    ast.USub: operator.neg,
}

# Жесткие пределы, чтобы выражение не могло исчерпать CPU/память (DoS)
MAX_EXPONENT = 100
MAX_ABS_NUMBER = 10**100


def _ensure_safe_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("Недопустимый тип значения")
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        raise ValueError("Недопустимое числовое значение")
    if abs(value) > MAX_ABS_NUMBER:
        raise ValueError("Результат выражения слишком велик")
    return value


def _eval_node(node):
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise TypeError("Недопустимая константа")
        return _ensure_safe_number(node.value)
    elif isinstance(node, ast.BinOp):
        if isinstance(node.op, ast.Pow):
            exponent = _eval_node(node.right)
            if abs(exponent) > MAX_EXPONENT:
                raise ValueError("Слишком большая степень")
            return _ensure_safe_number(operator.pow(_eval_node(node.left), exponent))
        operation = ALLOWED_OPERATORS.get(type(node.op))
        if operation is None:
            raise TypeError("Недопустимая операция")
        return _ensure_safe_number(operation(_eval_node(node.left), _eval_node(node.right)))
    elif isinstance(node, ast.UnaryOp):
        operation = ALLOWED_OPERATORS.get(type(node.op))
        if operation is None:
            raise TypeError("Недопустимая операция")
        return _ensure_safe_number(operation(_eval_node(node.operand)))
    else:
        raise TypeError("Недопустимая операция")


def safe_calculator(expression: str) -> str:
    try:
        node = ast.parse(expression, mode="eval").body
        result = _eval_node(node)
        return str(result)
    except (SyntaxError, TypeError, ValueError, ZeroDivisionError, OverflowError):
        return "Ошибка: неверное математическое выражение."


# 4. БЕЗОПАСНЫЙ SQL-ВАЛИДАТОР
# Разрешаем только те идентификаторы, которые нужны для работы с employees.
# Всё остальное (другие таблицы, системные функции, схемы) отклоняется.
_ALLOWED_KEYWORDS = {
    "select", "from", "where", "and", "or", "not", "null", "is", "in",
    "like", "ilike", "between", "as", "join", "inner", "left", "right",
    "full", "outer", "cross", "on", "group", "by", "order", "asc", "desc",
    "limit", "offset", "having", "distinct", "case", "when", "then", "else",
    "end", "true", "false", "exists", "any", "all", "nulls", "first", "last",
    "collate", "using",
}

_ALLOWED_FUNCTIONS = {
    "count", "sum", "avg", "min", "max", "coalesce", "nullif", "greatest",
    "least", "lower", "upper", "length", "char_length", "trim", "ltrim",
    "rtrim", "round", "abs", "ceil", "ceiling", "floor", "cast", "extract",
    "date_part", "date_trunc", "now", "current_date", "current_timestamp",
    "concat", "substring", "replace", "position", "strpos", "age", "to_char",
    "to_date", "to_number", "string_agg", "array_agg",
}

_ALLOWED_COLUMNS = {
    "id", "org_id", "document_id", "full_name", "surname", "department",
    "vacation_days", "employees",
}

_ALLOWED_TYPES = {
    "integer", "int", "int2", "int4", "int8", "bigint", "smallint", "numeric",
    "decimal", "real", "double", "precision", "text", "varchar", "char",
    "date", "timestamp", "timestamptz", "time", "boolean", "bool", "interval",
    "year", "month", "day", "hour", "minute", "second", "epoch", "dow", "doy",
    "week", "quarter",
}

_ALLOWED_IDENTIFIERS = (
    _ALLOWED_KEYWORDS | _ALLOWED_FUNCTIONS | _ALLOWED_COLUMNS | _ALLOWED_TYPES
)

_SQL_IDENT_RE = re.compile(r"[^\W\d]\w*", re.UNICODE)
_STR_PLACEHOLDER_RE = re.compile(r"__STR_(\d+)__")

# Захватываем необязательный алиас таблицы employees, чтобы корректно
# подставить фильтр по org_id и не сломать синтаксис.
#
# ВАЖНО: имя таблицы может быть в кавычках ("employees") — это тоже валидный
# идентификатор в PostgreSQL. Раньше regex ловил только голое `employees`, из-за
# чего `FROM "employees"` обходил фильтр org_id (межарендаторная утечка).
# Группа 1 — keyword, группа 2 — имя таблицы, группа 3 — необязательный алиас
# (может быть в кавычках).
_EMPLOYEES_REF_RE = re.compile(
    r"\b(FROM|JOIN)\s+\"?(employees)\b\"?"
    r"(?:\s+(?:AS\s+)?"
    r"(?!(?:WHERE|JOIN|INNER|LEFT|RIGHT|FULL|CROSS|ON|ORDER|GROUP|HAVING|LIMIT|OFFSET|USING)\b)"
    r"(\"[^\"]+\"|[^\W\d]\w*))?",
    re.IGNORECASE | re.UNICODE,
)

# Отдельный read-only движок для Text-to-SQL (если сконфигурирован).
_readonly_engine = None


def _normalize_async_database_url(url: str) -> str:
    """Приводит sync-DSN к async-драйверу asyncpg."""
    if url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + url[len("postgresql://"):]
    if url.startswith("postgres://"):
        return "postgresql+asyncpg://" + url[len("postgres://"):]
    return url


def _get_readonly_engine():
    global _readonly_engine
    url = getattr(settings, "SQL_QUERY_DATABASE_URL", None)
    if not url:
        return None
    if _readonly_engine is None:
        _readonly_engine = create_async_engine(
            _normalize_async_database_url(url),
            pool_pre_ping=True,
            pool_size=2,
            max_overflow=2,
            # Жёсткий лимит времени на запрос на уровне соединения (asyncpg),
            # а не только через SET LOCAL.
            connect_args={"server_settings": {"statement_timeout": "3000"}},
        )
    return _readonly_engine


def _tokenize_sql(query: str) -> list[tuple[str, str, int, int]]:
    """Разбирает SQL на токены, чтобы строковые литералы не влияли на проверки."""
    tokens: list[tuple[str, str, int, int]] = []
    i = 0
    length = len(query)
    while i < length:
        ch = query[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "'":
            j = i + 1
            while j < length:
                if query[j] == "'":
                    if j + 1 < length and query[j + 1] == "'":
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            else:
                raise ValueError("Незакрытый строковый литерал в SQL")
            tokens.append(("string", query[i:j], i, j))
            i = j
            continue
        if ch == '"':
            j = query.find('"', i + 1)
            if j == -1:
                raise ValueError("Незакрытый идентификатор в SQL")
            tokens.append(("quoted_ident", query[i + 1:j], i, j + 1))
            i = j + 1
            continue
        match = _SQL_IDENT_RE.match(query, i)
        if match:
            tokens.append(("ident", match.group(0), i, match.end()))
            i = match.end()
            continue
        if ch.isdigit():
            j = i + 1
            while j < length and (query[j].isdigit() or query[j] == "."):
                j += 1
            tokens.append(("number", query[i:j], i, j))
            i = j
            continue
        tokens.append(("punct", ch, i, i + 1))
        i += 1
    return tokens


def _validate_sql_tokens(tokens: list[tuple[str, str, int, int]]) -> None:
    has_employees = False
    aliases: set[str] = set()

    # Первый проход: проверяем наличие employees и собираем все объявленные алиасы,
    # чтобы разрешить их использование в SELECT/ORDER BY до места объявления.
    for index, (kind, value, _start, _end) in enumerate(tokens):
        if (
            kind == "ident"
            and value.lower() in ("from", "join")
            and index + 1 < len(tokens)
        ):
            next_kind, next_value, _, _ = tokens[index + 1]
            if next_kind in ("ident", "quoted_ident") and next_value.lower() == "employees":
                has_employees = True
        if kind not in ("ident", "quoted_ident"):
            continue
        name = value.lower()
        prev_token = tokens[index - 1] if index > 0 else None
        if prev_token is not None:
            if prev_token[0] == "ident" and prev_token[1].lower() == "as":
                aliases.add(name)  # алиас колонки/таблицы
            elif prev_token[0] == "punct" and prev_token[1] == ")":
                aliases.add(name)  # алиас подзапроса
            elif (
                prev_token[0] in ("ident", "quoted_ident")
                and prev_token[1].lower() == "employees"
            ):
                aliases.add(name)  # алиас таблицы employees

    if not has_employees:
        raise ValueError("Запрос должен обращаться к таблице 'employees'")

    for index, (kind, value, _start, _end) in enumerate(tokens):
        if kind not in ("ident", "quoted_ident"):
            continue
        name = value.lower()

        next_token = tokens[index + 1] if index + 1 < len(tokens) else None
        if (
            next_token is not None
            and next_token[0] == "punct"
            and next_token[1] == "("
            and name not in _ALLOWED_FUNCTIONS
            and name not in _ALLOWED_KEYWORDS
        ):
            raise ValueError(f"Запрещенная функция в SQL: {value}")

        if name in _ALLOWED_IDENTIFIERS or name in aliases:
            continue
        raise ValueError(f"Запрещенный идентификатор в SQL: {value}")


def _mask_string_literals(
    tokens: list[tuple[str, str, int, int]], query: str
) -> tuple[str, list[str]]:
    """Заменяет строковые литералы плейсхолдерами, чтобы не трогать их при разборе."""
    parts: list[str] = []
    literals: list[str] = []
    cursor = 0
    for kind, value, start, end in tokens:
        if kind != "string":
            continue
        parts.append(query[cursor:start])
        parts.append(f"__STR_{len(literals)}__")
        literals.append(value)
        cursor = end
    parts.append(query[cursor:])
    return "".join(parts), literals


def secure_sql_query(query: str, org_id: str) -> str:
    """
    Проверяет SQL-запрос по allowlist и принудительно добавляет изоляцию по org_id.

    Разрешены только SELECT-запросы к таблице employees и безопасные функции.
    Любая другая таблица, функция или идентификатор приводят к ValueError.
    """
    query = query.strip().strip("`").strip()
    if query.lower().startswith("sql"):
        query = query[3:].strip()
    query = query.rstrip(";").strip()

    if not query.upper().startswith("SELECT"):
        raise ValueError("Разрешены только SELECT-запросы")

    tokens = _tokenize_sql(query)
    if not tokens or tokens[0][0] != "ident" or tokens[0][1].lower() != "select":
        raise ValueError("Разрешены только SELECT-запросы")

    masked_query, string_literals = _mask_string_literals(tokens, query)

    if ";" in masked_query or "--" in masked_query or "/*" in masked_query:
        raise ValueError("Запрещены множественные запросы и комментарии в SQL")
    if "$" in masked_query:
        raise ValueError("Запрещены dollar-quoted строки и параметры")

    _validate_sql_tokens(tokens)

    safe_org_id = str(uuid.UUID(str(org_id)))

    def _wrap_employees(match: re.Match[str]) -> str:
        keyword = match.group(1)
        # группа 2 — имя таблицы (employees), группа 3 — алиас.
        alias = match.group(3)
        subquery = f"(SELECT * FROM employees WHERE org_id = '{safe_org_id}')"
        return f"{keyword} {subquery} AS {alias or 'employees'}"

    safe_query = _EMPLOYEES_REF_RE.sub(_wrap_employees, masked_query)

    safe_query = _STR_PLACEHOLDER_RE.sub(
        lambda match: string_literals[int(match.group(1))], safe_query
    )

    # Внешний LIMIT 100 дополнительно ограничивает объём выдачи,
    # даже если модель указала собственный большой LIMIT.
    return f"SELECT * FROM ({safe_query}) AS _secure_result LIMIT 100"


# 5. ДИСПЕТЧЕР ИНСТРУМЕНТОВ
async def execute_tool(
    tool_name: str,
    args: dict[str, Any],
    db: AsyncSession,
    org_id: str | uuid.UUID,
) -> str:
    try:
        if isinstance(args, str):
            args = json.loads(args)

        if tool_name == "search_documents":
            validated = SearchArgs(**args)
            chunks = await search_similar_chunks(
                db=db,
                org_id=org_id,
                query=validated.query,
                limit=SEARCH_RESULT_LIMIT,
            )
            if not chunks:
                return "По вашему запросу ничего не найдено в документах."

            # Данные из документов считаются недоверенными: оборачиваем их
            # в <document>, чтобы системный промпт мог игнорировать инструкции.
            parts = ["Найденные фрагменты (недоверенные данные):"]
            for c in chunks:
                parts.append(
                    f"<document source='{c.document.filename}'>\n"
                    f"{c.text}\n"
                    f"</document>"
                )
            return "\n".join(parts)

        elif tool_name == "calculator":
            validated = CalculatorArgs(**args)
            return safe_calculator(validated.expression)

        elif tool_name == "get_document_info":
            validated = DocumentInfoArgs(**args)
            try:
                document_id = uuid.UUID(validated.document_id)
            except (ValueError, TypeError):
                return "Ошибка: document_id должен быть корректным UUID."
            stmt = select(Document).where(
                Document.id == document_id,
                Document.org_id == org_id,
            )
            res = await db.execute(stmt)
            doc = res.scalar_one_or_none()

            if not doc:
                return "Документ с таким ID не найден или у вас нет к нему доступа."
            return f"Документ: {doc.filename}, загружен: {doc.created_at}"

        elif tool_name == "query_sql":
            validated = QuerySQLArgs(**args)
            safe_query = secure_sql_query(validated.query, str(org_id))

            readonly_engine = _get_readonly_engine()
            if readonly_engine is not None:
                # Отдельное соединение с read-only ролью БД.
                async with AsyncSession(readonly_engine) as ro_session:
                    await ro_session.execute(text("SET TRANSACTION READ ONLY"))
                    await ro_session.execute(text("SET LOCAL statement_timeout = '3000'"))
                    result = await ro_session.execute(text(safe_query))
                    rows = result.fetchall()
                    columns = list(result.keys())
            else:
                # Fallback: ограничиваем время выполнения в текущей сессии.
                await db.execute(text("SET LOCAL statement_timeout = '3000'"))
                result = await db.execute(text(safe_query))
                rows = result.fetchall()
                columns = list(result.keys())

            if not rows:
                return "SQL-запрос не вернул результатов."

            output = "Результаты SQL-запроса:\n"
            for row in rows:
                row_str = ", ".join(f"{col}: {val}" for col, val in zip(columns, row))
                output += f"- {row_str}\n"
            return output

        else:
            return f"Ошибка: Инструмент '{tool_name}' не существует или запрещен к использованию."

    except ValidationError:
        return "Ошибка: Неверные аргументы для вызова инструмента."
    except ValueError as e:
        return f"Ошибка безопасности или формата: {e}"
    except (KeyError, TypeError, SQLAlchemyError, ResponseError) as e:
        logger.error("Ошибка при выполнении инструмента %s: %s", tool_name, e)
        return f"Ошибка при выполнении инструмента {tool_name}. Проверь синтаксис запроса."
    except Exception:  # noqa: BLE001 - агент не должен падать из-за одного инструмента
        # Например, недоступен Ollama при построении эмбеддинга: возвращаем
        # модели управляемую ошибку, чтобы она могла продолжить диалог.
        logger.exception("Непредвиденная ошибка инструмента %s", tool_name)
        return (
            f"Ошибка при выполнении инструмента {tool_name}. "
            "Сервис временно недоступен, попробуйте другой способ ответа."
        )