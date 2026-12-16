import argparse
import hashlib
import json
import sys
from pathlib import Path
from threading import Lock, Thread

import chromadb
from chromadb.errors import NotFoundError
from sentence_transformers import SentenceTransformer
from transformers import logging as transformers_logging

from chunker import PROJECT_ROOT, Chunk, chunk_file, corpus_files

MODEL_NAME = "BAAI/bge-m3"
INDEX_ROOT = PROJECT_ROOT / "indexes" / "chroma"
COLLECTIONS = {
    "A": "documentation_a",
    "B1": "documentation_b1",
    "B2": "documentation_b2",
}
_model = None
_model_lock = Lock()
transformers_logging.disable_progress_bar()


def load_model() -> SentenceTransformer:
    global _model
    if _model is None:
        with _model_lock:
            if _model is None:
                _model = SentenceTransformer(MODEL_NAME)
    return _model


def preload_model() -> None:
    try:
        load_model()
    except Exception:
        pass


def start_model_preload() -> None:
    Thread(target=preload_model, daemon=True).start()


def get_client(index_root: Path = INDEX_ROOT) -> chromadb.PersistentClient:
    return chromadb.PersistentClient(path=str(index_root))


def get_collection(
    client: chromadb.PersistentClient, config: str, rebuild: bool = False
) -> chromadb.Collection:
    name = COLLECTIONS[config]
    if rebuild:
        try:
            client.delete_collection(name)
        except NotFoundError:
            pass
    collection = client.get_or_create_collection(
        name=name,
        metadata={"model": MODEL_NAME, "hnsw:space": "cosine"},
    )
    if collection.metadata.get("model") != MODEL_NAME:
        raise ValueError(
            f"Коллекция {name} использует другую модель. Запустите build --rebuild."
        )
    return collection


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def chunk_metadata(chunk: Chunk, source_hash: str) -> dict[str, str | bool]:
    return {
        "file": chunk.file,
        "section_path": " > ".join(chunk.section_path),
        "noise": chunk.noise,
        "deprecated": chunk.deprecated,
        "links": json.dumps(chunk.links, ensure_ascii=False),
        "file_hash": source_hash,
    }


def add_file(
    collection: chromadb.Collection,
    model: SentenceTransformer,
    path: Path,
    root: Path,
    config: str,
    source_hash: str,
) -> int:
    chunks = chunk_file(
        path,
        root,
        strip_noise=config in ("B1", "B2"),
        strip_deprecated=config == "B2",
    )
    embeddings = model.encode(
        [chunk.text for chunk in chunks],
        convert_to_numpy=True,
        normalize_embeddings=True,
        show_progress_bar=False,
    ).tolist()
    collection.add(
        ids=[chunk.id for chunk in chunks],
        documents=[chunk.text for chunk in chunks],
        embeddings=embeddings,
        metadatas=[chunk_metadata(chunk, source_hash) for chunk in chunks],
    )
    return len(chunks)


def build_index(
    config: str = "A",
    root: Path = PROJECT_ROOT,
    index_root: Path = INDEX_ROOT,
    rebuild: bool = False,
) -> dict[str, int]:
    client = get_client(index_root)
    collection = get_collection(client, config, rebuild)
    existing = collection.get(include=["metadatas"])
    known: dict[str, dict[str, object]] = {}
    for chunk_id, metadata in zip(existing["ids"], existing["metadatas"], strict=True):
        known.setdefault(str(metadata["file"]), {"hash": metadata["file_hash"], "ids": []})
        known[str(metadata["file"])]["ids"].append(chunk_id)

    paths = corpus_files(root)
    current_files = {path.relative_to(root).as_posix() for path in paths}
    removed_files = sorted(set(known) - current_files)
    removed_chunks = 0
    for file in removed_files:
        ids = known[file]["ids"]
        collection.delete(ids=ids)
        removed_chunks += len(ids)

    changed = []
    skipped_files = 0
    for path in paths:
        relative = path.relative_to(root).as_posix()
        source_hash = file_hash(path)
        if relative in known and known[relative]["hash"] == source_hash:
            skipped_files += 1
            continue
        if relative in known:
            collection.delete(ids=known[relative]["ids"])
        changed.append((path, source_hash))

    model = load_model() if changed else None
    added_chunks = 0
    for path, source_hash in changed:
        added_chunks += add_file(collection, model, path, root, config, source_hash)

    stats = {
        "added_files": len(changed),
        "added_chunks": added_chunks,
        "skipped_files": skipped_files,
        "removed_files": len(removed_files),
        "removed_chunks": removed_chunks,
    }
    print(
        f"Конфигурация {config}: добавлено файлов {stats['added_files']}, "
        f"чанков {stats['added_chunks']}; пропущено файлов {stats['skipped_files']}; "
        f"удалено файлов {stats['removed_files']}, чанков {stats['removed_chunks']}."
    )
    return stats


def search_index(
    query: str,
    config: str = "A",
    top_k: int = 5,
    index_root: Path = INDEX_ROOT,
    print_results: bool = True,
) -> list[dict[str, object]]:
    if top_k < 1:
        raise ValueError("top-k должен быть положительным целым числом.")
    client = get_client(index_root)
    try:
        collection = client.get_collection(COLLECTIONS[config])
    except NotFoundError as error:
        raise ValueError(
            f"Коллекция {COLLECTIONS[config]} не найдена. Сначала выполните build --config {config}."
        ) from error
    if collection.metadata.get("model") != MODEL_NAME:
        raise ValueError("Модель коллекции не совпадает с BAAI/bge-m3.")
    count = collection.count()
    if count == 0:
        if print_results:
            print("Индекс пуст.")
        return []
    model = load_model()
    embedding = model.encode(
        [query], convert_to_numpy=True, normalize_embeddings=True, show_progress_bar=False
    ).tolist()
    result = collection.query(
        query_embeddings=embedding,
        n_results=min(top_k, count),
        include=["documents", "metadatas", "distances"],
    )
    rows = [
        {
            "id": chunk_id,
            "document": document,
            "metadata": metadata,
            "score": 1 - distance,
        }
        for chunk_id, document, metadata, distance in zip(
            result["ids"][0],
            result["documents"][0],
            result["metadatas"][0],
            result["distances"][0],
            strict=True,
        )
    ]
    rows.sort(key=lambda row: row["score"], reverse=True)
    if print_results:
        for rank, row in enumerate(rows, 1):
            metadata = row["metadata"]
            print(
                f"\n{rank}. Близость: {row['score']:.4f}\n"
                f"Файл: {metadata['file']}\n"
                f"Раздел: {metadata['section_path']}\n"
                f"ID: {row['id']}\n"
                f"Текст:\n{row['document']}"
            )
    return rows


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Локальный векторный индекс документации")
    subparsers = parser.add_subparsers(dest="command", required=True)

    build_parser = subparsers.add_parser("build")
    build_parser.add_argument("--config", choices=COLLECTIONS, default="A")
    build_parser.add_argument("--rebuild", action="store_true")

    search_parser = subparsers.add_parser("search")
    search_parser.add_argument("query")
    search_parser.add_argument("--config", choices=COLLECTIONS, default="A")
    search_parser.add_argument("--top-k", type=int, default=5)

    args = parser.parse_args()
    try:
        if args.command == "build":
            build_index(config=args.config, rebuild=args.rebuild)
        else:
            search_index(args.query, config=args.config, top_k=args.top_k)
    except ValueError as error:
        parser.exit(1, f"Ошибка: {error}\n")


if __name__ == "__main__":
    main()
