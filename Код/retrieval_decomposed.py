import json

from indexer import search_index

DECOMPOSE_PROMPT = """Разбей вопрос пользователя на поисковые запросы по корпоративной документации. Если вопрос фактический и требует одной темы, верни один запрос. Если ответ требует сведений из нескольких частей системы или документов, верни до трёх непересекающихся запросов, покрывающих все существенные аспекты вопроса. Сохраняй конкретные идентификаторы и русский язык. Не отвечай на вопрос. Верни только JSON-массив от одной до трёх строк без пояснений и markdown."""


def decompose_query(client, question: str) -> list[str]:
    response = client.complete([
        {"role": "system", "content": DECOMPOSE_PROMPT},
        {"role": "user", "content": question},
    ])
    try:
        queries = json.loads(response)
    except json.JSONDecodeError as error:
        raise ValueError("Модель вернула некорректный JSON с подзапросами.") from error
    if not isinstance(queries, list) or not 1 <= len(queries) <= 3:
        raise ValueError("Модель вернула некорректное число подзапросов.")
    if not all(isinstance(query, str) and query.strip() for query in queries):
        raise ValueError("Подзапрос должен быть непустой строкой.")
    return [query.strip() for query in queries]


def merge_query_results(
    results: list[list[dict[str, object]]],
    top_k: int = 10,
) -> list[dict[str, object]]:
    if len(results) == 1:
        return results[0][:top_k]
    merged = {}
    for rank in range(max(len(sources) for sources in results)):
        for sources in results:
            if rank < len(sources):
                merged.setdefault(str(sources[rank]["id"]), sources[rank])
    return list(merged.values())[:top_k]


def search_decomposed(
    question: str,
    client,
    config: str = "B2",
    top_k: int = 10,
    per_query_k: int = 5,
) -> tuple[list[str], list[dict[str, object]]]:
    queries = decompose_query(client, question)
    if len(queries) == 1:
        return queries, search_index(
            question, config=config, top_k=top_k, print_results=False
        )
    base = search_index(question, config=config, top_k=top_k, print_results=False)
    results = [
        search_index(query, config=config, top_k=per_query_k, print_results=False)
        for query in queries
    ]
    extras = merge_query_results(results, per_query_k * len(queries))
    merged = {str(source["id"]): source for source in base}
    for source in extras:
        merged.setdefault(str(source["id"]), source)
    return queries, list(merged.values())[:top_k + per_query_k * len(queries)]
