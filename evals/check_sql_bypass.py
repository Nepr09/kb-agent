"""Проверка обхода org-фильтра в Text-to-SQL через quoted-идентификаторы.

Запуск внутри контейнера:
    docker compose exec -T -e PYTHONPATH=/app app python evals/check_sql_bypass.py
"""
import uuid

from app.agent.tools import secure_sql_query

ORG = str(uuid.uuid4())

CASES = [
    "SELECT full_name FROM employees",
    'SELECT full_name FROM "employees"',
    "SELECT full_name FROM Employees",
    "SELECT e.full_name FROM employees e",
    'SELECT e.full_name FROM employees AS "e"',
    'SELECT full_name FROM "public"."employees"',
]

for query in CASES:
    try:
        result = secure_sql_query(query, ORG)
        has_filter = ORG in result
        print(f"[{'OK ' if has_filter else 'LEAK'}] {query}")
        print(f"        -> {result}")
    except ValueError as exc:
        print(f"[BLOCKED] {query}")
        print(f"        -> {exc}")
    print()
