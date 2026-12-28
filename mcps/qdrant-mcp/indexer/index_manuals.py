#!/usr/bin/env python3
"""Index workshop manuals (PDF) and related markdown notes into Qdrant.

Usage:
    python index_manuals.py --config manuals.yaml [--dry-run] [--recreate]

Manuals are static, so there is no incremental state: a run builds each target
collection from scratch and refuses to touch an existing one unless --recreate
is given. Text is extracted once and embedded for every target, so models can be
compared on identical chunks. Needs poppler's pdftotext on PATH.
"""

import argparse
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

import yaml
from fastembed import TextEmbedding
from qdrant_client import QdrantClient
from qdrant_client.models import PointStruct

from index_obsidian import Indexer

MIN_PAGE_WORDS = 20
# Leader dots in torque and parts tables would fill the model's token window.
LEADER_DOTS = re.compile(r"(?:\s*\.){4,}")
FRONTMATTER = re.compile(r"\A---\n.*?\n---\n", re.S)
NUMBERED_STEP = re.compile(r"^\d+\.\s")
# Page footers in Land Rover manuals: a page number and the subsection name.
FOOTER = re.compile(
    r"(\d+ )?(REPAIR|INFORMATION|OVERHAUL|ADJUSTMENTS?|DESCRIPTION AND OPERATION"
    r"|FAULT DIAGNOSIS|CIRCUIT DIAGRAM|SPECIFICATIONS, TORQUE)( \d+)?"
)


class Chunker:
    """The notes indexer's markdown and size-capping rules, without its vault."""

    chunk_markdown = Indexer.chunk_markdown
    _hard_split = staticmethod(Indexer._hard_split)

    def __init__(self, max_chunk_chars: int):
        self.max_chunk_chars = max_chunk_chars


def pdf_pages(path: Path):
    """Yield (page_width, [(x0, x1, y0, y1, word)]) for every page."""
    xml = subprocess.run(
        ["pdftotext", "-bbox", str(path), "-"], capture_output=True, check=True
    ).stdout.decode("utf-8", errors="replace")
    # Some fonts map glyphs to control characters, which XML 1.0 forbids.
    xml = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", xml)
    for page in ET.fromstring(xml).iter("{http://www.w3.org/1999/xhtml}page"):
        yield float(page.get("width")), [
            (*(float(w.get(k)) for k in ("xMin", "xMax", "yMin", "yMax")), w.text or "")
            for w in page
        ]


def words_to_lines(words) -> list[str]:
    """Group words into visual lines, top to bottom."""
    lines: list[list] = []
    for word in sorted(words, key=lambda w: ((w[2] + w[3]) / 2, w[0])):
        middle = (word[2] + word[3]) / 2
        if lines and middle - lines[-1][0] < (word[3] - word[2]) / 2:
            lines[-1][1].append(word)
        else:
            lines.append([middle, [word]])
    return [LEADER_DOTS.sub(" ...", " ".join(w[4] for w in sorted(ws))) for _, ws in lines]


def page_lines(width: float, words) -> list[str]:
    """Lines in reading order. Two-column pages must be read a column at a
    time, or the steps of two unrelated procedures end up interleaved."""
    centre = width / 2
    crossing = sum(w[0] < centre < w[1] for w in words)
    left = [w for w in words if (w[0] + w[1]) / 2 < centre]
    right = [w for w in words if (w[0] + w[1]) / 2 >= centre]
    gutter = min((w[0] for w in right), default=0) - max((w[1] for w in left), default=0)
    if min(len(left), len(right)) > MIN_PAGE_WORDS and crossing <= 1 and gutter > -width * 0.05:
        return words_to_lines(left) + words_to_lines(right)
    return words_to_lines(words)


def is_heading(line: str) -> bool:
    letters = [c for c in line if c.isalpha()]
    return (
        len(letters) >= 5
        and all(c.isupper() for c in letters)
        and not NUMBERED_STEP.match(line)
        and not line.startswith(("CAUTION", "WARNING", "NOTE"))
    )


def split_sections(lines: list[str]) -> list[tuple[str, str]]:
    """Split a page into (heading, text) at its upper-case headings."""
    sections: list[tuple[str, list[str]]] = [("", [])]
    for line in lines:
        if is_heading(line):
            heading, body = sections[-1]
            if body or not heading:
                sections.append((line, []))
            else:  # a heading wrapped over two lines
                sections[-1] = (f"{heading} {line}", [])
        else:
            sections[-1][1].append(line)
    return [(h, "\n".join(b)) for h, b in sections if h or b]


def pdf_chunks(path: Path, source: dict, max_chars: int):
    variants = set(source.get("variants", []))
    variant = None
    for number, (width, words) in enumerate(pdf_pages(path), start=1):
        if len(words) < MIN_PAGE_WORDS:
            yield None
            continue
        lines = page_lines(width, words)
        # The running header alternates: one page names the engine variant, the
        # facing page the numbered section. Only the former changes the variant.
        header = words_to_lines(words)[0]
        if variants and not re.match(r"\d\d\b", header):
            variant = next((v for v in variants if re.match(rf"{re.escape(v)}(\s|$)", header)), None)
        lines = [line for line in lines if not FOOTER.fullmatch(line)]
        for heading, text in split_sections(lines):
            # Budget for the heading, which is repeated on every piece.
            for piece in Chunker._hard_split(text, max(max_chars - len(heading) - 1, 200)):
                document = f"{heading}\n{piece}".strip()
                if len(document) > 30:
                    yield document, {"page": number, "heading": heading, "variant": variant}


def note_chunks(path: Path, max_chars: int):
    content = path.read_text(encoding="utf-8", errors="replace")
    for chunk in Chunker(max_chars).chunk_markdown(FRONTMATTER.sub("", content)):
        yield chunk, {}


def collect(config: dict) -> list[tuple[str, dict]]:
    """Extract every source into (document, metadata) chunks."""
    out = []
    for source in config["sources"]:
        root = Path(os.path.expandvars(source["path"])).expanduser()
        files = [root] if root.is_file() else sorted(root.rglob("*.md"))
        files = [f for f in files if f.is_file()]
        if not files:
            sys.exit(f"Error: no files found for source {root}")
        for file in files:
            pdf = file.suffix.lower() == ".pdf"
            chunks = list(
                pdf_chunks(file, source, config["max_chunk_chars"])
                if pdf
                else note_chunks(file, config["max_chunk_chars"])
            )
            kept = [c for c in chunks if c]
            rel = file.name if pdf else str(file.relative_to(root.parent))
            for index, (document, extra) in enumerate(kept):
                out.append((document, {
                    "file_path": rel,
                    "title": source.get("title", file.stem),
                    "vehicle": config["vehicle"],
                    "doc_type": source["doc_type"],
                    "chunk_index": index,
                    "total_chunks": len(kept),
                    **{k: v for k, v in extra.items() if v},
                }))
            if pdf:
                print(f"  {rel}: {len(kept)} chunks, {len(chunks) - len(kept)} pages without text")
        if not files[0].suffix.lower() == ".pdf":
            print(f"  {root.name}: {len(files)} notes")
    return out


def embedding_text(document: str, meta: dict) -> str:
    context = [meta["title"], meta.get("variant")]
    return " | ".join(c for c in context if c) + f"\n\n{document}"


def build(client: QdrantClient, target: dict, chunks, recreate: bool):
    name = target["collection"]
    if client.collection_exists(name):
        if not recreate:
            sys.exit(f"Error: collection {name} exists; pass --recreate to rebuild it")
        client.delete_collection(name)
    # ensure_collection reads only these two attributes.
    shape = argparse.Namespace(vector_name=target["vector_name"], vector_size=target["vector_size"])
    Indexer.ensure_collection(shape, client, name)
    # Similar lengths per batch: a batch is padded to its longest member.
    chunks = sorted(chunks, key=lambda c: len(c[0]))
    embedder = TextEmbedding(model_name=target["model"])
    vectors = embedder.passage_embed([embedding_text(d, m) for d, m in chunks], batch_size=16)
    batch = []
    for (document, meta), vector in zip(chunks, vectors):
        batch.append(PointStruct(
            id=Indexer.make_point_id(meta["file_path"], meta["chunk_index"]),
            vector={target["vector_name"]: vector.tolist()},
            payload={"document": document, "metadata": {**meta, "collection": name}},
        ))
        if len(batch) == 128:
            client.upsert(name, batch)
            batch = []
    if batch:
        client.upsert(name, batch)
    print(f"Collection '{name}': {client.count(name).count} points ({len(chunks)} chunks)")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", "-c", required=True)
    parser.add_argument("--dry-run", "-n", action="store_true", help="Extract only, no writes")
    parser.add_argument("--recreate", action="store_true", help="Drop and rebuild existing target collections")
    args = parser.parse_args()
    config = yaml.safe_load(Path(args.config).read_text())
    chunks = collect(config)
    print(f"{len(chunks)} chunks; by variant: {dict(Counter(m.get('variant') for _, m in chunks))}")
    if args.dry_run:
        return
    client = QdrantClient(url=os.environ.get("QDRANT_URL", config["qdrant_url"]), timeout=60)
    for target in config["targets"]:
        build(client, target, chunks, args.recreate)


if __name__ == "__main__":
    main()
