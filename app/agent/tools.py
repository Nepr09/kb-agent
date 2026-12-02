

import ast
import json
import operator
import re
import uuid
from typing import Any

from ollama import ResponseError
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Document
from app.rag.search import search_similar_chunks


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
            "description": "Выполняет SQL-запрос (только SELECT) к таблице employees (сотрудники). Используй для поиска сотрудников, ФИО, отделов, отпусков и подсчетов. Колонки: full_name, surname, department, vacation_days.",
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


def _eval_node(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    elif isinstance(node, ast.BinOp):
        return ALLOWED_OPERATORS[type(node.op)](_eval_node(node.left), _eval_node(node.right))
    elif isinstance(node, ast.UnaryOp):
        return ALLOWED_OPERATORS[type(node.op)](_eval_node(node.operand))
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
def secure_sql_query(query: str, org_id: str) -> str:
    """
    Проверяет SQL-запрос и принудительно добавляет изоляцию по org_id.
    """
    query = query.strip().strip("`").strip()
    if query.lower().startswith("sql"):
        query = query[3:].strip()
    query = query.rstrip(";").strip()

    if ";" in query or "--" in query or "/*" in query:
        raise ValueError("Запрещены множественные запросы и комментарии в SQL")

    if not query.upper().startswith("SELECT"):
        raise ValueError("Разрешены только SELECT-запросы")

    forbidden = [
        "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE",
        "CREATE", "GRANT", "REVOKE", "UNION", "INTO", "EXEC",
        "PG_CATALOG", "INFORMATION_SCHEMA", "PG_SLEEP",
    ]
    for word in forbidden:
        if re.search(rf"\b{word}\b", query, re.IGNORECASE):
            raise ValueError(f"Запрещенное ключевое слово: {word}")

    safe_org_id = str(uuid.UUID(str(org_id)))

    pattern = re.compile(r"\b(FROM|JOIN)\s+employees\b", re.IGNORECASE)
    if not pattern.search(query):
        raise ValueError("Запрос должен обращаться к таблице 'employees'")

    safe_query = pattern.sub(
        rf"\1 (SELECT * FROM employees WHERE org_id = '{safe_org_id}') AS employees",
        query,
    )

    if not re.search(r"\bLIMIT\b", safe_query, re.IGNORECASE):
        safe_query += " LIMIT 100"

    return safe_query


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
                limit=5,  
            )
            if not chunks:
                return "По вашему запросу ничего не найдено в документах."

            result_text = "Найденные фрагменты:\n"
            for c in chunks:
                result_text += f"- Из файла '{c.document.filename}': {c.text}\n"
            return result_text

        elif tool_name == "calculator":
            validated = CalculatorArgs(**args)
            return safe_calculator(validated.expression)

        elif tool_name == "get_document_info":
            validated = DocumentInfoArgs(**args)
            stmt = select(Document).where(
                Document.id == uuid.UUID(validated.document_id),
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

            result = await db.execute(text(safe_query))
            rows = result.fetchall()

            if not rows:
                return "SQL-запрос не вернул результатов."

            columns = result.keys()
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
        print(f"Ошибка при выполнении инструмента {tool_name}: {e}")
        return f"Ошибка при выполнении инструмента {tool_name}. Проверь синтаксис запроса."