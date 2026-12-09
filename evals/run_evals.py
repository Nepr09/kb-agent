import asyncio
import json
import re
import time
import uuid
from pathlib import Path

import aiofiles
import httpx

BASE_URL = "http://app:8000"
PASSWORD = "eval_password123"


def normalize(text: str) -> str:
    """Приводит текст к виду, удобному для сравнения фактов.

    - нижний регистр;
    - ё -> е (иначе "не нашёл" не совпадает с "не нашел");
    - схлопывание пробелов.
    """
    text = (text or "").lower().replace("ё", "е")
    return re.sub(r"\s+", " ", text).strip()


def contains_fact(answer_normalized: str, fact: str) -> bool:
    """Ищет факт по границам слов, чтобы "2" не совпадало с "12"."""
    pattern = r"(?<!\w)" + re.escape(normalize(fact)) + r"(?!\w)"
    return re.search(pattern, answer_normalized) is not None


async def setup_user_and_docs(client: httpx.AsyncClient) -> dict[str, str]:
    """Создаёт изолированного пользователя/организацию на каждый прогон.

    Уникальные email и org_name гарантируют:
    - первого пользователя новой организации -> права администратора;
    - отсутствие дубликатов документов между прогонами;
    - отдельный rate-limit на пользователя.
    """
    run_id = uuid.uuid4().hex[:8]
    email = f"eval_{run_id}@company.com"
    org_name = f"Eval Org {run_id}"

    await client.post(
        f"{BASE_URL}/auth/register",
        json={"email": email, "password": PASSWORD, "org_name": org_name},
    )
    res = await client.post(
        f"{BASE_URL}/auth/login",
        data={"username": email, "password": PASSWORD},
    )
    res.raise_for_status()
    token = res.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    docs_dir = Path("evals/docs")
    for file_path in sorted(docs_dir.glob("*.txt")):
        async with aiofiles.open(file_path, "rb") as f:
            content = await f.read()
        upload = await client.post(
            f"{BASE_URL}/admin/documents",
            headers=headers,
            files={"file": (file_path.name, content, "text/plain")},
        )
        if upload.status_code == 200:
            print(f"Загружен документ: {file_path.name}")
        else:
            print(
                f"  ! Не удалось загрузить {file_path.name}: "
                f"{upload.status_code} {upload.text}"
            )
    return headers


async def main():
    async with httpx.AsyncClient(timeout=120.0) as client:
        print("Подготовка пользователя и документов...")
        headers = await setup_user_and_docs(client)

        async with aiofiles.open("evals/questions.json", "r", encoding="utf-8") as f:
            questions = json.loads(await f.read())

        results = []
        total_time = 0.0
        fact_hits = 0
        source_hits = 0
        source_recall_hits = 0
        refusal_hits = 0
        total_questions_with_source = 0
        total_negative_questions = 0

        print("\nЗапуск оценки (это может занять несколько минут)...")
        for q in questions:
            start_time = time.time()

            res = await client.post(
                f"{BASE_URL}/chat/",
                headers=headers,
                json={"question": q["question"]},
            )

            # Обработка Rate Limit (429) с повторными попытками.
            retry_count = 0
            while res.status_code == 429 and retry_count < 3:
                print(f"[{q['id']}/{len(questions)}] Rate Limit. Ждём 60 секунд...")
                await asyncio.sleep(60)
                retry_count += 1
                start_time = time.time()
                res = await client.post(
                    f"{BASE_URL}/chat/",
                    headers=headers,
                    json={"question": q["question"]},
                )

            elapsed = time.time() - start_time
            total_time += elapsed

            if res.status_code == 200:
                data = res.json()
                answer_raw = data.get("answer", "")
                sources = data.get("sources", []) or []
            else:
                print(
                    f"[{q['id']}/{len(questions)}] Ошибка API "
                    f"(код {res.status_code}). Ответ не получен."
                )
                answer_raw = "ошибка сервера"
                sources = []

            answer = normalize(answer_raw)
            sources_names = normalize(
                " ".join(str(s.get("filename", "")) for s in sources)
            )

            fact_found = any(
                contains_fact(answer, fact) for fact in q["expected_facts"]
            )
            if fact_found:
                fact_hits += 1

            # Две независимые метрики:
            # - цитирование: имя нужного файла есть в тексте ответа;
            # - recall: нужный файл попал в выдачу поиска (sources).
            source_cited = False
            source_in_context = False
            if q["expected_source"]:
                total_questions_with_source += 1
                expected_source = normalize(q["expected_source"])
                source_cited = expected_source in answer
                source_in_context = expected_source in sources_names
                if source_cited:
                    source_hits += 1
                if source_in_context:
                    source_recall_hits += 1
            else:
                total_negative_questions += 1
                if fact_found:
                    refusal_hits += 1

            results.append(
                {
                    "id": q["id"],
                    "question": q["question"],
                    "answer": answer_raw,
                    "fact_ok": fact_found,
                    "source_cited": source_cited,
                    "source_in_context": source_in_context,
                    "has_source": bool(q["expected_source"]),
                    "time": elapsed,
                }
            )
            print(
                f"[{q['id']}/{len(questions)}] "
                f"Факт: {'OK' if fact_found else 'FAIL'}, "
                f"Время: {elapsed:.1f}s"
            )

        accuracy = (fact_hits / len(questions)) * 100
        source_accuracy = (
            (source_hits / total_questions_with_source * 100)
            if total_questions_with_source
            else 0
        )
        source_recall_accuracy = (
            (source_recall_hits / total_questions_with_source * 100)
            if total_questions_with_source
            else 0
        )
        refusal_accuracy = (
            (refusal_hits / total_negative_questions * 100)
            if total_negative_questions
            else 0
        )
        avg_time = total_time / len(questions)

        report = f"""# Результаты оценки качества (Evals)

**Дата тестирования:** {time.strftime('%Y-%m-%d %H:%M:%S')}
**Всего вопросов:** {len(questions)}

## Метрики
| Метрика | Значение |
|---------|----------|
| Общая точность (по фактам) | **{accuracy:.1f}%** |
| Точность источников (цитирование в ответе) | **{source_accuracy:.1f}%** |
| Полнота источников (попадание в выдачу поиска) | **{source_recall_accuracy:.1f}%** |
| Честность (корректные отказы) | **{refusal_accuracy:.1f}%** |
| Среднее время ответа | **{avg_time:.2f} сек** |

## Детализация
| ID | Вопрос | Ответ агента | Факт | Источник | Время |
|----|--------|--------------|------|----------|-------|
"""
        for r in results:
            fact_ok = "OK" if r["fact_ok"] else "FAIL"
            if not r["has_source"]:
                source_ok = "N/A"
            elif r["source_cited"]:
                source_ok = "OK"
            elif r["source_in_context"]:
                source_ok = "CTX"
            else:
                source_ok = "FAIL"
            report += (
                f"| {r['id']} | {r['question']} | {r['answer']} | "
                f"{fact_ok} | {source_ok} | {r['time']:.2f}s |\n"
            )

        failed = [r for r in results if not r["fact_ok"]]
        report += "\n## Провалы по фактам\n"
        if failed:
            for r in failed:
                report += f"- **Q{r['id']}**: {r['question']}\n"
        else:
            report += "Нет.\n"

        async with aiofiles.open("evals/results.md", "w", encoding="utf-8") as f:
            await f.write(report)

        print("\nОценка завершена! Результаты сохранены в evals/results.md")
        print(
            f"Точность: {accuracy:.1f}%, "
            f"Цитирование источников: {source_accuracy:.1f}%, "
            f"Recall источников: {source_recall_accuracy:.1f}%, "
            f"Честность: {refusal_accuracy:.1f}%, "
            f"Среднее время: {avg_time:.2f}с"
        )


if __name__ == "__main__":
    asyncio.run(main())
