import argparse
import hashlib
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent
CORPUS_DIRECTORIES = ("Документация", "Шум_Хабр")
HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
FENCE_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})")
LINK_RE = re.compile(r"(?<![\w./-])[\w./-]+\.md\b")


@dataclass(frozen=True)
class Chunk:
    id: str
    text: str
    file: str
    section_path: list[str]
    noise: bool
    deprecated: bool
    links: list[str]


def corpus_files(root: Path = PROJECT_ROOT) -> list[Path]:
    files = [
        path
        for directory in CORPUS_DIRECTORIES
        for path in (root / directory).rglob("*.md")
        if path != root / "Шум_Хабр" / "README.md"
    ]
    return sorted(files, key=lambda path: path.relative_to(root).as_posix())


def origin(path: Path, root: Path = PROJECT_ROOT) -> tuple[bool, bool]:
    parts = path.relative_to(root).parts
    return parts[0] == "Шум_Хабр", "Устаревшее" in parts


def clean_header(
    lines: list[str], noise: bool, deprecated: bool, strip_noise: bool, strip_deprecated: bool
) -> list[str]:
    lines = lines.copy()
    if deprecated and strip_deprecated and lines:
        lines[0] = re.sub(r"^(#\s+)УСТАРЕВШЕЕ\.\s*", r"\1", lines[0])

    remove = (noise and strip_noise) or (deprecated and strip_deprecated)
    if not remove:
        return lines
    start = next((i for i, line in enumerate(lines) if line.startswith(">")), None)
    if start is None or any(line.strip() for line in lines[1:start]):
        return lines
    end = start
    while end < len(lines) and lines[end].startswith(">"):
        end += 1
    block = "\n".join(lines[start:end]).lower()
    is_status = "статус:" in block and (
        (noise and "не источник истины" in block)
        or (deprecated and "не действует" in block)
    )
    if is_status:
        del lines[start:end]
    return lines


def chunk_file(
    path: Path,
    root: Path = PROJECT_ROOT,
    strip_noise: bool = False,
    strip_deprecated: bool = False,
) -> list[Chunk]:
    relative = path.relative_to(root).as_posix()
    noise, deprecated = origin(path, root)
    lines = clean_header(
        path.read_text(encoding="utf-8").splitlines(),
        noise,
        deprecated,
        strip_noise,
        strip_deprecated,
    )
    headings: list[tuple[int, str]] = []
    buffer: list[str] = []
    chunks: list[Chunk] = []
    repetitions: dict[tuple[str, ...], int] = {}
    fence: tuple[str, int] | None = None

    def finish_section() -> None:
        content = "\n".join(buffer).strip()
        if not content:
            return
        section_path = [title for _, title in headings] or [path.stem]
        section_key = tuple(section_path)
        repetition = repetitions.get(section_key, 0) + 1
        repetitions[section_key] = repetition
        identity = json.dumps([relative, section_path, repetition], ensure_ascii=False)
        chunk_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        text = f"Файл: {relative}\nРаздел: {' > '.join(section_path)}\n\n{content}"
        links = list(dict.fromkeys(LINK_RE.findall(content)))
        chunks.append(Chunk(chunk_id, text, relative, section_path, noise, deprecated, links))

    for line in lines:
        marker = FENCE_RE.match(line)
        if fence:
            if re.match(rf"^[ ]{{0,3}}{re.escape(fence[0])}{{{fence[1]},}}[ \t]*$", line):
                fence = None
        elif marker:
            fence = (marker.group(1)[0], len(marker.group(1)))
        else:
            match = HEADING_RE.match(line)
            if match:
                finish_section()
                buffer = []
                level = len(match.group(1))
                title = match.group(2).strip()
                while headings and headings[-1][0] >= level:
                    headings.pop()
                headings.append((level, title))
        buffer.append(line)
    finish_section()
    return chunks


def chunk_corpus(
    root: Path = PROJECT_ROOT, strip_noise: bool = False, strip_deprecated: bool = False
) -> list[Chunk]:
    return [
        chunk
        for path in corpus_files(root)
        for chunk in chunk_file(path, root, strip_noise, strip_deprecated)
    ]


def print_stats(chunks: list[Chunk]) -> None:
    print("Файл | Чанки | Мин | Сред | Макс")
    for file in dict.fromkeys(chunk.file for chunk in chunks):
        sizes = [len(chunk.text) for chunk in chunks if chunk.file == file]
        print(f"{file} | {len(sizes)} | {min(sizes)} | {sum(sizes) / len(sizes):.1f} | {max(sizes)}")
    sizes = [len(chunk.text) for chunk in chunks]
    print(f"ИТОГО | {len(sizes)} | {min(sizes)} | {sum(sizes) / len(sizes):.1f} | {max(sizes)}")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Разбиение Markdown-корпуса на чанки")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("stats", "show"):
        subparser = subparsers.add_parser(command)
        subparser.add_argument("--config", choices=("A", "B1", "B2"), default="A")
    args = parser.parse_args()
    chunks = chunk_corpus(
        strip_noise=args.config in ("B1", "B2"),
        strip_deprecated=args.config == "B2",
    )
    if args.command == "stats":
        print_stats(chunks)
    else:
        for chunk in chunks:
            print(json.dumps(asdict(chunk), ensure_ascii=False))


if __name__ == "__main__":
    main()
