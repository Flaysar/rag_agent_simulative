from indexer import search_index

CANDIDATE_K = 30
EXTRA_K = 5


def add_diverse_sources(
    candidates: list[dict[str, object]],
    top_k: int = 10,
    extra_k: int = EXTRA_K,
) -> list[dict[str, object]]:
    if top_k < 1 or extra_k < 0:
        raise ValueError("top-k должен быть положительным, а число дополнений неотрицательным.")
    base = candidates[:top_k]
    selected_ids = {str(source["id"]) for source in base}
    base_files = {str(source["metadata"]["file"]) for source in base}
    remaining = [source for source in candidates[top_k:] if str(source["id"]) not in selected_ids]
    extras = []
    extra_files = set()
    for source in remaining:
        file = str(source["metadata"]["file"])
        if file in base_files:
            continue
        extras.append(source)
        extra_files.add(file)
        if len(extras) == extra_k:
            return [*base, *extras]
    for source in remaining:
        file = str(source["metadata"]["file"])
        if file in extra_files:
            continue
        if source in extras:
            continue
        extras.append(source)
        extra_files.add(file)
        if len(extras) == extra_k:
            break
    return [*base, *extras]


def search_additive(
    query: str,
    config: str = "B2",
    top_k: int = 10,
    candidate_k: int = CANDIDATE_K,
    extra_k: int = EXTRA_K,
    print_results: bool = False,
) -> list[dict[str, object]]:
    candidates = search_index(
        query,
        config=config,
        top_k=max(candidate_k, top_k),
        print_results=False,
    )
    selected = add_diverse_sources(candidates, top_k, extra_k)
    if print_results:
        for rank, source in enumerate(selected, 1):
            metadata = source["metadata"]
            print(
                f"{rank}. {source['score']:.6f} | {metadata['file']} | "
                f"{metadata['section_path']}"
            )
    return selected
