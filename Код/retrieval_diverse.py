from indexer import search_index

CANDIDATE_K = 30
MAX_PER_FILE = 2


def diversify_sources(
    sources: list[dict[str, object]],
    top_k: int = 10,
    max_per_file: int = MAX_PER_FILE,
) -> list[dict[str, object]]:
    if top_k < 1 or max_per_file < 1:
        raise ValueError("top-k и лимит на файл должны быть положительными целыми числами.")
    selected = []
    file_counts = {}
    for source in sources:
        file = str(source["metadata"]["file"])
        if file_counts.get(file, 0) >= max_per_file:
            continue
        selected.append(source)
        file_counts[file] = file_counts.get(file, 0) + 1
        if len(selected) == top_k:
            break
    return selected


def search_diverse(
    query: str,
    config: str = "B2",
    top_k: int = 10,
    candidate_k: int = CANDIDATE_K,
    max_per_file: int = MAX_PER_FILE,
    print_results: bool = False,
) -> list[dict[str, object]]:
    candidates = search_index(
        query,
        config=config,
        top_k=max(candidate_k, top_k),
        print_results=False,
    )
    selected = diversify_sources(candidates, top_k, max_per_file)
    if print_results:
        for rank, source in enumerate(selected, 1):
            metadata = source["metadata"]
            print(
                f"{rank}. {source['score']:.6f} | {metadata['file']} | "
                f"{metadata['section_path']}"
            )
    return selected
