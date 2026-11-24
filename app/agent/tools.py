import ast
import operator
from typing import Dict, Any
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Document
from app.rag.search import search_similar_chunks

# ==========================================
# 1. СХЕМЫ АРГУМЕНТОВ (Pydantic) для валидации
# ==========================================
class SearchArgs(BaseModel):
    query: str = Field(..., max_length=500, description="Поисковый запрос")

class CalculatorArgs(BaseModel):
    expression: str = Field(..., max_length=100, description="Математическое выражение")

class DocumentInfoArgs(BaseModel):
    document_id: str = Field(..., description="UUID документа")


# 2. ОПИСАНИЕ ИНСТРУМЕНТОВ ДЛЯ OLLAMA
# Это JSON-схемы, которые мы передадим модели qwen2.5.
TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "search_documents",
            "description": "Поиск информации в базе знаний компании. Используй этот инструмент, если нужно найти ответ на вопрос в документах.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Поисковый запрос (ключевые слова)"}
                },
                "required": ["query"]
            }
        }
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
                "required": ["expression"]
            }
        }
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
                "required": ["document_id"]
            }
        }
    }
]

# ==========================================
# 3. БЕЗОПАСНЫЙ КАЛЬКУЛЯТОР (Без eval)
# ==========================================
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
    if isinstance(node, ast.Constant):
        return node.value
    elif isinstance(node, ast.BinOp):
        return ALLOWED_OPERATORS[type(node.op)](_eval_node(node.left), _eval_node(node.right))
    elif isinstance(node, ast.UnaryOp):
        return ALLOWED_OPERATORS[type(node.op)](_eval_node(node.operand))
    else:
        raise TypeError("Недопустимая операция")

def safe_calculator(expression: str) -> str:
    try:
        # Парсим строку в AST (абстрактное синтаксическое дерево)
        node = ast.parse(expression, mode='eval').body
        result = _eval_node(node)
        return str(result)
    except Exception:
        return "Ошибка: неверное математическое выражение."

# 4. ДИСПЕТЧЕР ИНСТРУМЕНТОВ
async def execute_tool(
    tool_name: str, 
    args: Dict[str, Any], 
    db: AsyncSession, 
    org_id: str  # <--- БЕРЕМ ИЗ ТОКЕНА, А НЕ ОТ МОДЕЛИ
) -> str:
    """
    Выполняет инструмент по имени. 
    Здесь мы валидируем аргументы и принудительно внедряем org_id.
    """
    try:
        if tool_name == "search_documents":
            # 1. Валидация аргументов через Pydantic
            validated = SearchArgs(**args)
            
            # 2. Вызов поиска СТРОГО по org_id из токена
            chunks = await search_similar_chunks(
                db=db, 
                org_id=org_id, 
                query=validated.query, 
                limit=3
            )
            if not chunks:
                return "По вашему запросу ничего не найдено в документах."
            
            # Формируем текстовый ответ для модели
            result_text = "Найденные фрагменты:\n"
            for c in chunks:
                result_text += f"- Из файла '{c.document.filename}': {c.text}\n"
            return result_text

        elif tool_name == "calculator":
            validated = CalculatorArgs(**args)
            return safe_calculator(validated.expression)

        elif tool_name == "get_document_info":
            validated = DocumentInfoArgs(**args)
            # Проверяем, что документ принадлежит этой организации!
            stmt = select(Document).where(
                Document.id == validated.document_id, 
                Document.org_id == org_id # <--- Изоляция данных
            )
            res = await db.execute(stmt)
            doc = res.scalar_one_or_none()
            
            if not doc:
                return "Документ с таким ID не найден или у вас нет к нему доступа."
            return f"Документ: {doc.filename}, загружен: {doc.created_at}"

        else:
            return f"Ошибка: Инструмент '{tool_name}' не существует или запрещен к использованию."

    except ValidationError:
        return "Ошибка: Неверные аргументы для вызова инструмента."
    except Exception as e:
        # В аудит-логе мы запишем полную ошибку, а модели отдадим общую фразу
        return "Произошла ошибка при выполнении инструмента."