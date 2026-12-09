import uuid

import pytest

from app.agent.tools import secure_sql_query

ORG_ID = str(uuid.uuid4())

ALLOWED_QUERIES = [
    "SELECT full_name FROM employees WHERE surname = 'Иванов'",
    "SELECT count(*) FROM employees",
    "SELECT e.full_name FROM employees e WHERE e.department = 'IT' ORDER BY e.full_name LIMIT 5",
    "SELECT full_name FROM employees e JOIN employees m ON e.id = m.id",
    "SELECT vacation_days - 5 AS rest FROM employees",
    "SELECT * FROM (SELECT full_name FROM employees) AS sub",
    "SELECT full_name FROM employees WHERE surname = 'FROM employees'",
    'SELECT full_name FROM "employees"',
    'SELECT e.full_name FROM employees AS "e"',
    'SELECT "e".full_name FROM employees "e"',
]

BLOCKED_QUERIES = [
    "SELECT u.email, u.hashed_password FROM employees, users u",
    "SELECT * FROM employees JOIN users ON true",
    "SELECT (SELECT hashed_password FROM users LIMIT 1) FROM employees",
    "SELECT pg_read_file('/etc/passwd') FROM employees",
    "SELECT * FROM employees; DROP TABLE users",
    "SELECT * FROM employees -- comment",
    "SELECT * FROM employees WHERE id IN (SELECT id FROM users)",
    "SELECT * FROM organizations",
    "SELECT * FROM employees WHERE org_id = $1",
    "WITH x AS (SELECT * FROM employees) SELECT * FROM x",
    "UPDATE employees SET vacation_days = 0",
]


@pytest.mark.parametrize("query", ALLOWED_QUERIES)
def test_allowed_queries_get_org_filter_and_limit(query):
    result = secure_sql_query(query, ORG_ID)
    assert ORG_ID in result
    assert "LIMIT 100" in result.upper()


@pytest.mark.parametrize("query", BLOCKED_QUERIES)
def test_blocked_queries_raise(query):
    with pytest.raises(ValueError):
        secure_sql_query(query, ORG_ID)


def test_alias_is_preserved():
    result = secure_sql_query("SELECT e.full_name FROM employees e", ORG_ID)
    assert "AS e" in result
    assert "AS employees" not in result


def test_quoted_employees_gets_org_filter():
    """Регресс: `FROM "employees"` раньше обходил фильтр org_id."""
    result = secure_sql_query('SELECT full_name FROM "employees"', ORG_ID)
    assert ORG_ID in result
    assert "WHERE org_id" in result


def test_quoted_alias_is_preserved():
    result = secure_sql_query('SELECT e.full_name FROM employees AS "e"', ORG_ID)
    assert 'AS "e"' in result
    assert "AS AS" not in result


def test_invalid_org_id_is_rejected():
    with pytest.raises(ValueError):
        secure_sql_query("SELECT full_name FROM employees", "not-a-uuid")


def test_namesakes_query_is_allowed():
    from app.agent.loop import NAMESAKE_SQL

    result = secure_sql_query(NAMESAKE_SQL, ORG_ID)
    assert "string_agg" in result.lower()
    assert "HAVING" in result.upper()
    assert "department" in result.lower()
    assert ORG_ID in result
