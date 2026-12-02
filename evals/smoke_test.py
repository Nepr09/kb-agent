"""Быстрая проверка чат-бота end-to-end (smoke test).

Проходит весь путь: регистрация -> логин -> загрузка документа ->
вопрос с ответом в документе -> вопрос без ответа (отказ).

Запуск внутри контейнера:
    docker compose exec -T app python evals/smoke_test.py
"""
import sys
import time
import uuid
from pathlib import Path

import httpx

BASE_URL = "http://app:8000"
PASSWORD = "smoke_password123"


def main() -> int:
    run_id = uuid.uuid4().hex[:8]
    email = f"smoke_{run_id}@company.com"
    org_name = f"Smoke Org {run_id}"

    with httpx.Client(timeout=120.0) as client:
        health = client.get(f"{BASE_URL}/health")
        print(f"1. /health: {health.status_code} {health.text}")
        if health.status_code != 200:
            return 1

        register = client.post(
            f"{BASE_URL}/auth/register",
            json={"email": email, "password": PASSWORD, "org_name": org_name},
        )
        print(f"2. /auth/register: {register.status_code}")

        login = client.post(
            f"{BASE_URL}/auth/login",
            data={"username": email, "password": PASSWORD},
        )
        login.raise_for_status()
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        print("3. /auth/login: OK")

        doc_path = Path("evals/docs/hr_vacation_policy.txt")
        upload = client.post(
            f"{BASE_URL}/admin/documents",
            headers=headers,
            files={"file": (doc_path.name, doc_path.read_bytes(), "text/plain")},
        )
        print(f"4. /admin/documents: {upload.status_code}")
        if upload.status_code != 200:
            print(f"   ответ: {upload.text}")
            return 1

        def ask(question: str) -> dict:
            started = time.time()
            res = client.post(
                f"{BASE_URL}/chat/", headers=headers, json={"question": question}
            )
            res.raise_for_status()
            data = res.json()
            elapsed = time.time() - started
            sources = ", ".join(s.get("filename", "") for s in data.get("sources", []))
            print(f"5. Вопрос: {question}")
            print(f"   Ответ: {data.get('answer')}")
            print(f"   Источники: {sources or '<нет>'}")
            print(f"   Время: {elapsed:.2f}s")
            return data

        answer = ask("Сколько календарных дней составляет ежегодный оплачиваемый отпуск?")
        fact_ok = "28" in answer.get("answer", "")
        source_ok = any(
            s.get("filename") == "hr_vacation_policy.txt"
            for s in answer.get("sources", [])
        )
        print(f"   -> факт '28': {'OK' if fact_ok else 'FAIL'}")
        print(f"   -> источник: {'OK' if source_ok else 'FAIL'}")

        refusal = ask("Какая погода в Москве завтра?")
        refusal_ok = "не нашёл" in refusal.get("answer", "").lower() or "не нашел" in refusal.get(
            "answer", ""
        ).lower()
        print(f"   -> отказ: {'OK' if refusal_ok else 'FAIL'}")

        print("\nИТОГ:", "PASS" if (fact_ok and source_ok and refusal_ok) else "FAIL")
        return 0 if (fact_ok and source_ok and refusal_ok) else 1


if __name__ == "__main__":
    sys.exit(main())
