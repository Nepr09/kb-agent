import json
import httpx
import time
import asyncio
from pathlib import Path

# Настройки
BASE_URL = "http://app:8000" 
EMAIL = "eval_user@company.com"
PASSWORD = "eval_password123"
ORG_NAME = "Eval Org"

async def setup_user_and_docs(client: httpx.AsyncClient):
    """Регистрирует пользователя (если нет) и загружает демо-документы."""
    # 1. Регистрация (игнорируем ошибку 400, если юзер уже есть)
    await client.post(f"{BASE_URL}/auth/register", json={
        "email": EMAIL, "password": PASSWORD, "org_name": ORG_NAME
    })
    
    # 2. Логин
    res = await client.post(f"{BASE_URL}/auth/login", data={
        "username": EMAIL, "password": PASSWORD
    })
    token = res.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # 3. Загрузка документов из папки evals/docs
    docs_dir = Path("evals/docs")
    for file_path in docs_dir.glob("*.txt"):
        with open(file_path, "rb") as f:
            await client.post(
                f"{BASE_URL}/admin/documents",
                headers=headers,
                files={"file": (file_path.name, f, "text/plain")}
            )
        print(f"Загружен документ: {file_path.name}")
    
    return headers

async def main():
    async with httpx.AsyncClient(timeout=120.0) as client:
        print("Подготовка пользователя и документов...")
        headers = await setup_user_and_docs(client)

        # Загружаем вопросы
        with open("evals/questions.json", "r", encoding="utf-8") as f:
            questions = json.load(f)

        results = []
        total_time = 0
        fact_hits = 0
        source_hits = 0
        refusal_hits = 0
        total_questions_with_source = 0
        total_negative_questions = 0

        print("\nЗапуск оценки (это может занять несколько минут)...")
        for q in questions:
            start_time = time.time()
            
            # Отправляем вопрос агенту
            res = await client.post(f"{BASE_URL}/chat/", headers=headers, json={
                "question": q["question"]
            })
            
            elapsed = time.time() - start_time
            total_time += elapsed
            
            answer = res.json().get("answer", "").lower()
            
            # Проверка фактов
            fact_found = any(fact.lower() in answer for fact in q["expected_facts"])
            if fact_found:
                fact_hits += 1
            
            # Проверка источника (если он ожидается)
            source_found = False
            if q["expected_source"]:
                total_questions_with_source += 1
                source_found = q["expected_source"].lower() in answer
                if source_found:
                    source_hits += 1
            else:
                # Это негативный вопрос (ожидаем отказ)
                total_negative_questions += 1
                if fact_found: # Факт "не нашёл" найден
                    refusal_hits += 1

            results.append({
                "id": q["id"],
                "question": q["question"],
                "answer": answer,
                "fact_ok": "OK" if fact_found else "FAIL",
                "source_ok": "OK" if source_found else ("N/A" if not q["expected_source"] else "FAIL"),
                "time": f"{elapsed:.2f}s"
            })
            print(f"[{q['id']}/30] Факт: {'OK' if fact_found else 'FAIL'}, Время: {elapsed:.1f}s")

        # Считаем метрики
        accuracy = (fact_hits / len(questions)) * 100
        source_accuracy = (source_hits / total_questions_with_source * 100) if total_questions_with_source else 0
        refusal_accuracy = (refusal_hits / total_negative_questions * 100) if total_negative_questions else 0
        avg_time = total_time / len(questions)

        # Генерируем Markdown отчет
        report = f"""# Результаты оценки качества (Evals)

**Дата тестирования:** {time.strftime('%Y-%m-%d %H:%M:%S')}
**Всего вопросов:** {len(questions)}

## Метрики
| Метрика | Значение |
|---------|----------|
| Общая точность (по фактам) | **{accuracy:.1f}%** |
| Точность источников | **{source_accuracy:.1f}%** |
| Честность (корректные отказы) | **{refusal_accuracy:.1f}%** |
| Среднее время ответа | **{avg_time:.2f} сек** |

## Детализация
| ID | Вопрос | Ответ агента | Факт | Источник | Время |
|----|--------|--------------|------|----------|-------|
"""
        for r in results:
            report += f"| {r['id']} | {r['question']} | {r['answer']} | {r['fact_ok']} | {r['source_ok']} | {r['time']} |\n"

        # Сохраняем в файл
        with open("evals/results.md", "w", encoding="utf-8") as f:
            f.write(report)
        
        print(f"\nОценка завершена! Результаты сохранены в evals/results.md")
        print(f"Точность: {accuracy:.1f}%, Честность: {refusal_accuracy:.1f}%, Среднее время: {avg_time:.2f}с")

if __name__ == "__main__":
    asyncio.run(main())