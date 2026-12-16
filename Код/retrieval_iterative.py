import json

from assistant import build_xml_context
from indexer import search_index
from retrieval_diverse import diversify_sources

DECIDE_PROMPT = """Ты управляешь поиском по документации. По вопросу пользователя и текущему XML-контексту реши, достаточно ли сведений для полного ответа. Если достаточно, верни {"action":"answer"}. Если один из показанных файлов явно релевантен, но в показанных чанках не хватает конкретной части ответа, верни {"action":"retrieve_more","file":"точный путь файла из <file>"}. Косвенного вывода недостаточно: запрет должен быть прямо указан, а сценарий сбоя должен описывать последствия для зависимых подсистем и восстановление. Если ответ не покрывает все существенные аспекты вопроса и релевантный файл может содержать недостающее, запроси расширение. Не запрашивай расширение, когда прямой и полный ответ уже есть. Не отвечай на исходный вопрос и не выдумывай пути. Верни только JSON без markdown и пояснений."""

MAX_EXPANSIONS = 2
CHUNKS_PER_EXPANSION = 3


def decide_next_action(client, question: str, sources: list[dict[str, object]]) -> dict:
    prompt = f"{DECIDE_PROMPT}\n\n<context>\n{build_xml_context(sources)}\n</context>"
    response = client.complete([
        {"role": "system", "content": prompt},
        {"role": "user", "content": question},
    ])
    try:
        action = json.loads(response)
    except json.JSONDecodeError as error:
        raise ValueError("Модель вернула некорректный JSON действия.") from error
    if not isinstance(action, dict) or action.get("action") not in {"answer", "retrieve_more"}:
        raise ValueError("Модель вернула неизвестное действие.")
    return action


def expand_file(
    candidates: list[dict[str, object]],
    visible: list[dict[str, object]],
    file: str,
) -> list[dict[str, object]]:
    if file not in {str(source["metadata"]["file"]) for source in visible}:
        raise ValueError("Модель запросила файл вне текущего контекста.")
    visible_ids = {str(source["id"]) for source in visible}
    additional = []
    for source in candidates:
        if str(source["id"]) in visible_ids:
            continue
        if str(source["metadata"]["file"]) != file:
            continue
        additional.append(source)
        if len(additional) == CHUNKS_PER_EXPANSION:
            break
    return additional


def answer_iterative(
    question: str,
    client,
    config: str = "B2",
    top_k: int = 10,
    candidate_k: int = 30,
) -> tuple[str, list[dict[str, object]], list[dict[str, object]]]:
    candidates = search_index(
        question, config=config, top_k=candidate_k, print_results=False
    )
    visible = diversify_sources(candidates, top_k=top_k, max_per_file=2)
    actions = []
    for _ in range(MAX_EXPANSIONS):
        action = decide_next_action(client, question, visible)
        actions.append(action)
        if action["action"] == "answer":
            break
        additional = expand_file(candidates, visible, str(action.get("file", "")))
        if not additional:
            break
        visible.extend(additional)
    answer = client.answer([], question, visible)
    return answer, visible, actions
