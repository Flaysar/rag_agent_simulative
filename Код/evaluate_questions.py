"""Пакетный прогон контрольного набора вопросов через baseline retrieval.

Воспроизводит методику из openspec/changes/grounded-assistant-cli/evaluation.md:
каждый вопрос задаётся независимо, без истории диалога, с тем же промптом,
что у assistant.py, и с базовым поиском search_index (top_k=10).

Использование:
    python evaluate_questions.py [CONFIG] [LIMIT] [TAG]

CONFIG — A, B1 или B2 (по умолчанию B2, целевой сценарий).
LIMIT — необязательное ограничение числа вопросов (для пробного прогона).
TAG — необязательная метка прогона (например run2 для повторного), чтобы не
затирать результаты предыдущего запуска той же конфигурации.

Результат: JSONL в openspec/changes/grounded-assistant-cli/evaluation_<config>_45[_<tag>]_results.jsonl,
по строке на вопрос: номер, вопрос, ответ, время, источники с метаданными.
Если файл результатов уже существует, прогон возобновляется: вопросы,
присутствующие в файле, пропускаются.
"""

import json
import re
import sys
import time

from assistant import ANSWER_PROMPT, AssistantError, KimiClient, build_xml_context
from indexer import PROJECT_ROOT, search_index, start_model_preload

QUESTIONS_PATH = PROJECT_ROOT / "Контрольный_набор_вопросов.md"
RESULTS_DIR = PROJECT_ROOT / "openspec" / "changes" / "grounded-assistant-cli"
TOP_K = 10

QUESTION_RE = re.compile(r"\*\*(\d+)\.\s*(.+?)\*\*", re.DOTALL)

# В вопросе 24 жирный текст содержит мета-инструкцию оценщика
# («Помощник должен уточнить...»). Модели отправляется только сам вопрос,
# иначе инструкция подсказывает желаемое поведение и портит проверку.
# Вопрос 25 для единообразия тоже очищен от кавычек-обрамления.
QUESTION_OVERRIDES = {
    24: "Сколько мы продали сегодня?",
    25: "Какой курьерской службой мы доставляем заказы?",
}


def load_questions() -> list[tuple[int, str]]:
    text = QUESTIONS_PATH.read_text(encoding="utf-8")
    questions = []
    for match in QUESTION_RE.finditer(text):
        number = int(match.group(1))
        raw = " ".join(match.group(2).split())
        questions.append((number, QUESTION_OVERRIDES.get(number, raw)))
    return questions


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    config = sys.argv[1] if len(sys.argv) > 1 else "B2"
    limit = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    tag = sys.argv[3] if len(sys.argv) > 3 else ""
    suffix = f"_{tag}" if tag else ""
    out_path = RESULTS_DIR / f"evaluation_{config.lower()}_45{suffix}_results.jsonl"

    questions = load_questions()
    if limit:
        questions = questions[:limit]

    if out_path.exists():
        done_numbers = set()
        with out_path.open(encoding="utf-8") as existing:
            for line in existing:
                try:
                    done_numbers.add(json.loads(line)["number"])
                except (json.JSONDecodeError, KeyError):
                    continue
        questions = [(n, q) for n, q in questions if n not in done_numbers]
        print(f"Возобновление: в файле уже {len(done_numbers)} ответов, осталось {len(questions)}.")

    numbers = [number for number, _ in questions]
    print(f"Конфигурация: {config}. Вопросов к прогону: {len(questions)}; номера: {numbers}")
    if not questions:
        print("Все вопросы уже есть в файле результатов, нечего делать.")
        return

    client = KimiClient()
    start_model_preload()
    search_index("прогрев модели", config=config, top_k=1, print_results=False)
    print("Модель прогрета, начинаю прогон.")

    with out_path.open("a", encoding="utf-8") as out:
        for position, (number, question) in enumerate(questions, 1):
            started = time.perf_counter()
            sources = search_index(question, config=config, top_k=TOP_K, print_results=False)
            prompt = f"{ANSWER_PROMPT}\n\n<context>\n{build_xml_context(sources)}\n</context>"
            for attempt in range(4):
                try:
                    answer = client.complete([
                        {"role": "system", "content": prompt},
                        {"role": "user", "content": question},
                    ])
                    break
                except AssistantError as error:
                    if attempt == 3:
                        raise
                    delay = 20 * (attempt + 1)
                    print(f"  вопрос {number}: ошибка API ({error}), повтор через {delay} с...")
                    time.sleep(delay)
            elapsed = time.perf_counter() - started
            record = {
                "number": number,
                "question": question,
                "answer": answer,
                "elapsed_sec": round(elapsed, 3),
                "sources": [
                    {
                        "file": source["metadata"].get("file"),
                        "section": source["metadata"].get("section_path"),
                        "score": round(float(source["score"]), 6),
                        "noise": source["metadata"].get("noise"),
                        "deprecated": source["metadata"].get("deprecated"),
                    }
                    for source in sources
                ],
            }
            out.write(json.dumps(record, ensure_ascii=False) + "\n")
            out.flush()
            print(f"[{position}/{len(questions)}] вопрос {number}: {elapsed:.1f} с")

    print(f"Готово. Результаты: {out_path}")


if __name__ == "__main__":
    main()
