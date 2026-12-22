#!/usr/bin/env python3
"""Index Git repositories into a Qdrant 'code' collection."""

import argparse
import errno
import fcntl
import hashlib
import json
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from stat import S_ISREG

import yaml
from fastembed import TextEmbedding
from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance,
    HnswConfigDiff,
    OptimizersConfigDiff,
    PointStruct,
    VectorParams,
)
from tqdm import tqdm

from chunking import CodeChunker, is_generated, load_jina_tokenizer
from filters import (
    GitListingError,
    git_listing,
    looks_minified,
    normalize_repo_filter,
    should_index_name,
    should_index_stat,
    should_skip_dir as _should_skip_dir,
)

# --- Embedding hardware ---


def select_providers(accel: str | None) -> tuple[list, int]:
    """ONNX Runtime providers and batch size for INDEXER_ACCEL.

    Raises rather than substituting other hardware: a silent switch shows up
    only as an index that is hours behind.
    """
    if accel == "cpu":
        return ["CPUExecutionProvider"], 32
    if accel == "nvidia":
        return ["CUDAExecutionProvider"], 256
    if accel == "intel":
        ov_options = {
            "device_type": os.environ.get("OPENVINO_DEVICE", "GPU"),
            "precision": "FP16",
        }
        # Persist compiled blobs so restarts skip the model compile.
        ov_cache = os.environ.get("OPENVINO_CACHE_DIR")
        if ov_cache:
            ov_options["cache_dir"] = ov_cache
        # OpenVINO hands operators it does not support to the CPU provider.
        return [("OpenVINOExecutionProvider", ov_options), "CPUExecutionProvider"], 16
    raise ValueError(f"INDEXER_ACCEL must be cpu, nvidia or intel, not {accel!r}")


def require_provider(session, providers: list):
    """Raise unless the session runs on the provider that was asked for.

    ONNX Runtime drops a provider that fails to initialise and carries on with
    the CPU, reporting it only as a warning.
    """
    first = providers[0]
    wanted = first if isinstance(first, str) else first[0]
    active = session.get_providers()
    if not active or active[0] != wanted:
        raise RuntimeError(f"{wanted} did not start; ONNX Runtime is using {active}")


BATCH_SIZE = 32  # set from INDEXER_ACCEL or the config in main()

# --- Constants (tied to mcp-server-qdrant, not user-configurable) ---

# Default Qdrant collection name. Backwards-compatible default for configs
# that don't specify `qdrant_collection`. New work/public splits override
# this via the YAML field — see repos-work.yaml / repos-public.yaml.
DEFAULT_COLLECTION_NAME = "code"
EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
VECTOR_SIZE = 384
VECTOR_NAME = "fast-all-minilm-l6-v2"  # Must match mcp-server-qdrant's naming

# Language detection by extension (logic, not config)
LANG_MAP = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".go": "go",
    ".rs": "rust",
    ".rb": "ruby",
    ".java": "java",
    ".c": "c",
    ".cpp": "cpp",
    ".h": "c",
    ".hpp": "cpp",
    ".cs": "csharp",
    ".sh": "shell",
    ".bash": "shell",
    ".zsh": "shell",
    ".fish": "fish",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".json": "json",
    ".toml": "toml",
    ".md": "markdown",
    ".txt": "text",
    ".rst": "rst",
    ".html": "html",
    ".css": "css",
    ".scss": "scss",
    ".sql": "sql",
    ".tf": "terraform",
    ".hcl": "hcl",
    ".xml": "xml",
    ".plist": "xml",
    ".lua": "lua",
    ".vim": "vim",
    ".el": "elisp",
    ".ini": "ini",
    ".cfg": "ini",
    ".conf": "config",
}


def load_config(config_path: str) -> dict:
    """Load all configuration from repos.yaml."""
    path = Path(config_path)
    if not path.exists():
        print(f"Config not found: {path}")
        sys.exit(1)
    with open(path) as f:
        config = yaml.safe_load(f)
    config["repos_base"] = Path(config["repos_base"]).expanduser()
    config.update(normalize_repo_filter(config))
    config.setdefault("max_chunk_chars", 1200)
    # Token budget per chunk. The AST chunker (chunking.py) bounds every chunk by
    # real model tokens — the hard guarantee that no chunk can exceed the
    # embedder's budget regardless of content density. Replaces the char/line
    # heuristics that were bolted on to stop the embedder stalling.
    config.setdefault("max_tokens", 512)
    # Allow per-config Qdrant collection. Backwards compatible: old configs
    # without this field continue to write to the legacy "code" collection.
    config.setdefault("qdrant_collection", DEFAULT_COLLECTION_NAME)
    # Per-config embedding (backwards compatible: defaults to the legacy MiniLM
    # constants when no `embedding:` block is present). Lets a migration config
    # (e.g. repos-work-jina.yaml) target a different model + named vector.
    emb = config.get("embedding", {}) or {}
    config["embedding_model"] = emb.get("model", EMBEDDING_MODEL)
    config["vector_size"] = emb.get("vector_size", VECTOR_SIZE)
    config["vector_name"] = emb.get("vector_name", VECTOR_NAME)
    config["batch_size"] = emb.get("batch_size")  # None -> the hardware's default
    return config


def should_skip_dir(name: str, cfg: dict) -> bool:
    """Return True if directory should be skipped."""
    return _should_skip_dir(name, cfg)


def should_index_file(path: Path, cfg: dict) -> bool:
    """Return True if the file's name marks it as indexable. Size and file
    type need a stat, which walk_repo does only for files that pass this."""
    return should_index_name(path.name, cfg)


def detect_language(path: Path) -> str:
    """Detect language from file extension."""
    if path.name == "Dockerfile":
        return "dockerfile"
    if path.name == "Makefile":
        return "makefile"
    return LANG_MAP.get(path.suffix.lower(), "text")


def file_hash(path: Path) -> str:
    """Return MD5 hex digest of file contents."""
    return hashlib.md5(path.read_bytes()).hexdigest()


def stat_fingerprint(st: os.stat_result) -> dict:
    """The stat fields a state entry records so a later run can skip the hash."""
    return {"mtime_ns": st.st_mtime_ns, "size": st.st_size}


def can_skip_hash(prev: dict, st: os.stat_result) -> bool:
    """Return True if a file can be treated as unchanged without reading it.

    prev is the file's entry from the last run's state: {"hash", "chunks"},
    plus "mtime_ns" and "size" once a run has recorded them (older entries
    lack both). st is the stat walk_repo took before this run read the file.

    False is always safe: the caller then hashes the file and compares.
    """
    # TODO: decide when the stat fingerprint is trustworthy enough to skip
    # the hash.
    return False


def chunk_code(content: str, language: str, max_chars: int) -> list[str]:
    """Split code into chunks, using language-appropriate boundaries."""
    if language == "markdown":
        return chunk_by_headers(content, max_chars)

    if language in ("python",):
        return chunk_by_pattern(content, r"^(?:class |def |async def )", max_chars)
    if language in ("typescript", "javascript"):
        return chunk_by_pattern(
            content,
            r"^(?:export\s+)?(?:async\s+)?(?:function |class |const \w+ = |interface |type )",
            max_chars,
        )
    if language in ("go",):
        return chunk_by_pattern(content, r"^(?:func |type )", max_chars)
    if language in ("rust",):
        return chunk_by_pattern(
            content, r"^(?:pub\s+)?(?:fn |struct |enum |impl |trait |mod )", max_chars
        )
    if language in ("ruby",):
        return chunk_by_pattern(content, r"^(?:class |module |def )", max_chars)
    if language in ("shell",):
        return chunk_by_pattern(content, r"^(?:\w+\s*\(\)|function )", max_chars)
    if language in ("csharp", "java"):
        return chunk_by_pattern(
            content,
            r"^(?:public|private|protected|internal|static)?\s*(?:class |interface |enum |void |async |[\w<>\[\]]+\s+\w+\s*\()",
            max_chars,
        )

    return chunk_by_paragraphs(content, max_chars)


def chunk_by_headers(content: str, max_chars: int) -> list[str]:
    """Split markdown by header boundaries."""
    sections = re.split(r"(?=^#{1,3}\s)", content, flags=re.MULTILINE)
    chunks = []
    for section in sections:
        section = section.strip()
        if not section:
            continue
        if len(section) <= max_chars:
            chunks.append(section)
        else:
            chunks.extend(chunk_by_paragraphs(section, max_chars))
    return [c for c in chunks if len(c.strip()) > 30]


def chunk_by_pattern(content: str, pattern: str, max_chars: int) -> list[str]:
    """Split code by regex pattern (function/class definitions)."""
    sections = re.split(f"(?=(?:{pattern}))", content, flags=re.MULTILINE)
    chunks = []
    current = ""

    for section in sections:
        section = section.rstrip()
        if not section:
            continue

        if current and len(current) + len(section) + 1 > max_chars:
            chunks.append(current)
            current = section
        else:
            current = f"{current}\n{section}" if current else section

    if current:
        chunks.append(current)

    final = []
    for chunk in chunks:
        if len(chunk) <= max_chars:
            final.append(chunk)
        else:
            final.extend(chunk_by_lines(chunk, max_chars))

    return [c for c in final if len(c.strip()) > 30]


def chunk_by_paragraphs(content: str, max_chars: int) -> list[str]:
    """Split content by double-newline paragraph boundaries."""
    paragraphs = re.split(r"\n\n+", content)
    chunks = []
    current = ""

    for para in paragraphs:
        para = para.strip()
        if not para:
            continue
        if current and len(current) + len(para) + 2 > max_chars:
            chunks.append(current)
            current = para
        else:
            current = f"{current}\n\n{para}" if current else para

    if current:
        chunks.append(current)

    final = []
    for chunk in chunks:
        if len(chunk) <= max_chars:
            final.append(chunk)
        else:
            final.extend(chunk_by_lines(chunk, max_chars))

    return [c for c in final if len(c.strip()) > 30]


def chunk_by_lines(content: str, max_chars: int) -> list[str]:
    """Last resort: split by lines, hard-slicing any single line that itself
    exceeds max_chars. Minified/generated files are one giant line; without
    this an oversized chunk produces an enormous O(seq^2) attention allocation
    that OOMs or hangs the embedder (observed 9.6GB buffer + a hang on a large
    minified file). This is the funnel for every oversized chunk path, so the
    slice here guarantees no emitted chunk exceeds max_chars."""
    chunks = []
    current = ""

    for line in content.split("\n"):
        while len(line) > max_chars:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:max_chars])
            line = line[max_chars:]
        if current and len(current) + len(line) + 1 > max_chars:
            chunks.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line

    if current:
        chunks.append(current)

    return chunks


def load_state(state_file: Path) -> dict:
    """Load previous indexing state. A missing or unparseable file is empty."""
    if not state_file.exists():
        return {}
    try:
        return json.loads(state_file.read_text())
    except json.JSONDecodeError as exc:
        # save_state's in-place fallback can leave truncated JSON behind a
        # killed process. Starting empty costs one full reindex; raising would
        # fail every run until someone deleted the file by hand.
        print(f"WARNING: unreadable state file {state_file} ({exc}); starting empty")
        return {}


def lock_state(state_file: Path):
    """Wait for exclusive use of a state file, and return the open lock.

    A one-shot run and a watcher share this file from separate containers. Each
    saves the whole state as it read it, so overlapping runs would drop each
    other's entries and orphan their points. The kernel releases the lock when
    the process ends, however it ends.
    """
    handle = open(state_file.with_name(f"{state_file.name}.lock"), "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Waiting for another indexer run on this corpus to finish", flush=True)
        fcntl.flock(handle, fcntl.LOCK_EX)
    return handle


def save_state(state: dict, state_file: Path):
    """Persist indexing state."""
    # Serialize before touching the target: a formatting error then cannot leave
    # the live file truncated.
    payload = json.dumps(state, indent=2)

    # Prefer temp+rename over truncate-in-place: this file is the resume point
    # for a ~79 min build, so a crash mid-write would cost the entire run's
    # progress. os.replace is atomic within a volume, and the temp lives beside
    # the target so it is the same volume. The PID in the temp name keeps two
    # concurrent runs from writing the same scratch path and handing each other
    # a partial file.
    tmp_file = state_file.with_name(f"{state_file.name}.{os.getpid()}.tmp")
    try:
        tmp_file.write_text(payload)
        os.replace(tmp_file, state_file)
        return
    except OSError as exc:
        tmp_file.unlink(missing_ok=True)
        if exc.errno != errno.EBUSY:
            raise
    except BaseException:
        tmp_file.unlink(missing_ok=True)
        raise

    # EBUSY means the target is an individual bind-mounted file. Compose mounts
    # a state directory (INDEXER_STATE_DIR), where rename works; this covers a
    # deployment that still mounts the file by name. The kernel refuses rename(2)
    # onto an active mount point, so write through the existing inode instead.
    # This is NOT atomic - a kill mid-write leaves truncated JSON - but
    # load_state treats an unparseable file as absent, which costs a full
    # reindex rather than producing wrong data.
    state_file.write_text(payload)


def make_point_id(repo: str, file_path: str, chunk_index: int) -> str:
    """Generate a deterministic UUID for a chunk."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{repo}::{file_path}::{chunk_index}"))


def ensure_collection(client: QdrantClient, name: str):
    """Create collection if it doesn't exist."""
    collections = [c.name for c in client.get_collections().collections]
    if name not in collections:
        client.create_collection(
            collection_name=name,
            vectors_config={
                VECTOR_NAME: VectorParams(
                    size=VECTOR_SIZE, distance=Distance.COSINE, on_disk=True
                ),
            },
            # Keep vectors + the HNSW graph memory-mapped on disk rather than
            # RAM-resident. Large collections (code-work ~670k pts) otherwise
            # pin multiple GB of host RAM. memmap_threshold spills big segments.
            hnsw_config=HnswConfigDiff(on_disk=True),
            optimizers_config=OptimizersConfigDiff(memmap_threshold=20000),
        )
        print(f"  Created collection: {name}")


class EmbeddingPipeline:
    """The embedder plus the chunker built from its tokenizer, loaded on first use.

    Loading the ONNX model and its CUDA context costs about a gigabyte and tens
    of seconds, and a run in which no file changed never needs either.
    """

    def __init__(self, model_name: str, providers: list, max_tokens: int):
        self._model_name = model_name
        self._providers = providers
        self._max_tokens = max_tokens
        self._embedder: TextEmbedding | None = None
        self._chunker: CodeChunker | None = None

    @property
    def embedder(self) -> TextEmbedding:
        self._load()
        return self._embedder

    @property
    def chunker(self) -> CodeChunker:
        self._load()
        return self._chunker

    def _load(self):
        if self._embedder is not None:
            return
        print(f"  Loading embedding model {self._model_name} ({self._providers})")
        self._embedder = TextEmbedding(
            model_name=self._model_name, providers=self._providers
        )
        require_provider(self._embedder.model.model, self._providers)

        # AST/token-aware chunker, bounded by the model's REAL tokenizer. Pull
        # it from the embedder (FastEmbed loads it internally); use a copy with
        # truncation disabled so counting/splitting a huge data blob isn't
        # silently capped at the model's 8192 max. Safe: the chunker guarantees
        # <=max_tokens chunks, so the embedder never sees an over-length input.
        tokenizer = None
        src_tok = getattr(getattr(self._embedder, "model", None), "tokenizer", None)
        if src_tok is not None:
            try:
                from tokenizers import Tokenizer

                tokenizer = Tokenizer.from_str(src_tok.to_str())
                tokenizer.no_truncation()
                tokenizer.no_padding()
            except Exception:
                tokenizer = src_tok
        if tokenizer is None:  # last resort: cache glob, then chars/4 estimate
            tokenizer = load_jina_tokenizer(self._model_name)
        if tokenizer is not None:
            def count_tokens(s):
                return len(tokenizer.encode(s).ids)
        else:
            def count_tokens(s):
                return max(1, len(s) // 4)
        self._chunker = CodeChunker(
            count_tokens, max_tokens=self._max_tokens, tokenizer=tokenizer
        )
        print(
            f"  Chunker: tree-sitter AST | tokenizer="
            f"{'jina(real)' if tokenizer else 'ESTIMATE(chars/4)'} | "
            f"max_tokens={self._max_tokens}"
        )


def walk_repo(repo_path: Path, cfg: dict):
    """Walk repo yielding (path, stat) for indexable files, respecting skip
    patterns. The one stat taken here serves every later size/mtime check.

    In a git work tree, files git ignores are dropped and ignored directories
    are never descended into (the walk is not git-aware on its own, so
    gitignored build output or app data would otherwise be indexed). The
    skip/index rules still apply on top. Outside git, the plain walk runs."""
    listing = None
    oversized = 0
    if cfg["respect_gitignore"]:
        listing, how = git_listing(repo_path)
        print(f"  {repo_path.name}: " + (
            f"respecting .gitignore ({how})" if listing
            else f"filesystem walk, .gitignore not applied ({how})"))
    for root, dirs, files in repo_path.walk():
        dirs[:] = [d for d in dirs if not should_skip_dir(d, cfg)]
        if listing is not None:
            rel_root = root.relative_to(repo_path).as_posix()
            prefix = "" if rel_root == "." else rel_root + "/"
            dirs[:] = [d for d in dirs if listing.has_dir(prefix + d)]
            files = [f for f in files if listing.has_file(prefix + f)]

        for fname in sorted(files):
            fpath = root / fname
            # Name checks first: they are free, while every stat is a round
            # trip to the host filesystem on a Docker Desktop bind mount.
            if not should_index_file(fpath, cfg):
                continue
            # lstat, not stat: a file symlink reports S_IFLNK and fails the
            # regular-file check, keeping the corpus inside the repo roots
            # (symlinks can point at mutable user config or external data).
            try:
                st = fpath.lstat()
            except OSError:  # removed since the listing
                continue
            if not should_index_stat(st, cfg):
                oversized += S_ISREG(st.st_mode)
                continue
            yield fpath, st
    if oversized:
        print(f"  {repo_path.name}: skipped {oversized} file(s) over "
              f"max_file_bytes={cfg['max_file_bytes']}")


def index_repo(
    repo_name: str,
    repo_path: Path,
    cfg: dict,
    pipeline: EmbeddingPipeline,
    client: QdrantClient,
    prev_state: dict,
    new_state: dict,
    stats: dict,
    current_keys: set,
    dry_run: bool,
    collection_name: str,
) -> int:
    """Index a single repository. Returns count of files indexed."""
    max_chars = cfg["max_chunk_chars"]
    repo_files = 0

    # Chunks accumulate ACROSS files and are embedded in a single call once the
    # buffer reaches BATCH_SIZE. Embedding per file handed the GPU a handful of
    # chunks and then left it idle through the next file's stat/read/chunk work
    # — utilisation sampled every 2s during a live run read 0%, 0%, 85%, 0%, 85%.
    # Buffering keeps the device fed while the CPU prepares the next files.
    #
    # Each buffered entry keeps its OWN chunk list, because point ids are
    # make_point_id(repo, rel, chunk_index) and chunk_index must stay per-FILE:
    # a batch-wide counter would generate ids that overwrite the previous file's
    # points. Nothing is recorded in new_state until that file's vectors have
    # actually been upserted.
    pending = []  # per-file dicts awaiting embed + upsert
    pending_chunks = 0  # total chunks currently buffered

    def write_file_points(pf: dict, vectors: list):
        """Upsert one file's points, then record its state.

        Only ever called once that file's vectors exist. Recording state at
        buffer-add time would mark a file indexed whose vectors a later batch
        failure never wrote — the next run would skip it as unchanged and its
        content would be silently missing from the index.
        """
        nonlocal repo_files
        rel_str = pf["rel_str"]
        file_chunks = pf["chunks"]

        points = []
        # i is the index within THIS file, not within the batch.
        for i, (chunk, vector) in enumerate(zip(file_chunks, vectors)):
            point_id = make_point_id(repo_name, rel_str, i)
            points.append(
                PointStruct(
                    id=point_id,
                    vector={VECTOR_NAME: vector.tolist()},
                    payload={
                        "document": chunk,
                        "metadata": {
                            "repo": repo_name,
                            "file_path": rel_str,
                            "language": pf["language"],
                            "chunk_index": i,
                            "total_chunks": len(file_chunks),
                            "collection": collection_name,
                            "last_modified": pf["last_modified"],
                        },
                    },
                )
            )

        if not dry_run:
            # Delete old points first (chunk count may have changed)
            old_count = pf["old_chunks"]
            if old_count > 0:
                old_ids = [
                    make_point_id(repo_name, rel_str, i) for i in range(old_count)
                ]
                client.delete(collection_name=collection_name, points_selector=old_ids)

            # Batch upserts to stay under Qdrant's 32MB payload limit
            UPSERT_BATCH = 100
            for bi in range(0, len(points), UPSERT_BATCH):
                client.upsert(
                    collection_name=collection_name,
                    points=points[bi : bi + UPSERT_BATCH],
                )

        new_state[pf["state_key"]] = {
            "hash": pf["hash"],
            "chunks": len(file_chunks),
            **pf["fingerprint"],
        }
        stats["indexed"] += 1
        stats["chunks"] += len(file_chunks)
        repo_files += 1

    def record_skipped(state_key, rel_str, h, fingerprint, prev):
        """Remember a file that yields no points (empty, generated, no chunks).

        Unrecorded, it looks new to every later run and is re-read each time;
        a BOM-only placeholder even reaches the chunker and forces the model
        to load. Any points it had before it became skippable are removed.
        """
        old_chunks = (prev or {}).get("chunks", 0)
        if old_chunks and not dry_run:
            client.delete(
                collection_name=collection_name,
                points_selector=[
                    make_point_id(repo_name, rel_str, i) for i in range(old_chunks)
                ],
            )
        new_state[state_key] = {"hash": h, "chunks": 0, **fingerprint}
        stats["skipped"] += 1

    def embed_each(batch: list):
        """Re-embed a failed batch one file at a time.

        Error policy: one bad file must not cost the other ~255 good ones. On a
        batch-level failure every file is retried individually, so only the file
        that actually fails is dropped and counted — identical to the per-file
        behaviour before batching. A dropped file is absent from new_state, so
        the next run sees it as new and retries it.
        """
        for pf in batch:
            try:
                vectors = list(
                    pipeline.embedder.passage_embed(pf["texts"], batch_size=BATCH_SIZE)
                )
            except Exception as e:
                print(f"  ERROR embedding {pf['rel_str']}: {e}")
                stats["errors"] += 1
                continue
            write_file_points(pf, vectors)

    def flush():
        """Embed everything buffered in one call, then write it out per file."""
        nonlocal pending_chunks
        if not pending:
            return
        batch = list(pending)
        pending.clear()
        pending_chunks = 0

        texts = [t for pf in batch for t in pf["texts"]]
        try:
            vectors = list(pipeline.embedder.passage_embed(texts, batch_size=BATCH_SIZE))
        except Exception as e:
            print(f"  ERROR embedding batch of {len(batch)} files: {e}")
            embed_each(batch)
            return

        # Vectors are split back out by position, so a short return would pair
        # the wrong vector with the wrong chunk and poison the index silently.
        # Refuse to guess; fall back to the per-file path.
        if len(vectors) != len(texts):
            print(
                f"  ERROR batch embed returned {len(vectors)} vectors for "
                f"{len(texts)} chunks; re-embedding files individually"
            )
            embed_each(batch)
            return

        offset = 0
        for pf in batch:
            n = len(pf["chunks"])
            write_file_points(pf, vectors[offset : offset + n])
            offset += n

    # Collect files first so tqdm knows the total
    files = list(walk_repo(repo_path, cfg))
    total = len(files)
    is_tty = sys.stdout.isatty()

    for processed, (fpath, st) in enumerate(
        tqdm(
            files, desc=f"  {repo_name}", unit="file", leave=True,
            disable=not is_tty, mininterval=2.0,
        ),
        start=1,
    ):
        # Plain-text progress for non-TTY (container) logs every 100 files,
        # since tqdm's \r bar is disabled there. watcher.py streams this live.
        if not is_tty and (processed % 100 == 0 or processed == total):
            print(
                f"  {repo_name}: {processed}/{total} files "
                f"(indexed={stats['indexed']} unchanged={stats['unchanged']} "
                f"chunks={stats['chunks']})",
                flush=True,
            )
        rel = fpath.relative_to(repo_path)
        rel_str = str(rel)
        state_key = f"{repo_name}::{rel_str}"
        current_keys.add(state_key)

        # Check if file changed: stat fingerprint first, content hash second.
        prev = prev_state.get(state_key)
        if prev is not None and can_skip_hash(prev, st):
            new_state[state_key] = prev
            stats["unchanged"] += 1
            continue

        try:
            h = file_hash(fpath)
        except Exception as e:
            print(f"  ERROR hashing {rel}: {e}")
            stats["errors"] += 1
            continue

        # The fingerprint comes from the walk's stat, taken before the read
        # above. A write landing after that stat changes the next run's stat,
        # so recording it can never hide an edit; a stat taken after the read
        # could.
        fingerprint = stat_fingerprint(st)
        if prev is not None and prev["hash"] == h:
            # Content unchanged but the stat moved (a checkout or touch).
            # Refresh the fingerprint so the next run can skip the hash.
            new_state[state_key] = {**prev, **fingerprint}
            stats["unchanged"] += 1
            continue

        # Read file
        try:
            content = fpath.read_text(encoding="utf-8", errors="replace")
        except Exception as e:
            print(f"  ERROR reading {rel}: {e}")
            stats["errors"] += 1
            continue

        if not content.strip():
            record_skipped(state_key, rel_str, h, fingerprint, prev)
            continue

        # Skip auto-generated source (WCF Reference.cs, *.Designer.cs, etc.):
        # noise in a code-search index. Excluded by what the file IS, not by
        # size/line-length. Token chunking (below) already prevents any stall.
        if is_generated(content):
            record_skipped(state_key, rel_str, h, fingerprint, prev)
            continue

        # Minified bundles slip past the size cap and the .min.js rule (a
        # vendored or extension bundle rarely carries that suffix).
        if looks_minified(content, cfg):
            stats["minified"] += 1
            record_skipped(state_key, rel_str, h, fingerprint, prev)
            continue

        language = detect_language(fpath)
        chunks = pipeline.chunker.chunk(content, language)

        if not chunks:
            record_skipped(state_key, rel_str, h, fingerprint, prev)
            continue

        # Prepend file context to each chunk for better embeddings
        context_prefix = f"{repo_name}/{rel_str}"
        texts = [f"{context_prefix}\n\n{chunk}" for chunk in chunks]

        pending.append(
            {
                "state_key": state_key,
                "rel_str": rel_str,
                "hash": h,
                "language": language,
                "chunks": chunks,
                "texts": texts,
                "old_chunks": (prev or {}).get("chunks", 0),
                "fingerprint": fingerprint,
                # From the walk's stat rather than a stat at flush time: a file
                # removed between buffering and flushing would otherwise raise
                # and take the whole batch with it.
                "last_modified": datetime.fromtimestamp(
                    st.st_mtime, tz=timezone.utc
                ).isoformat(),
            }
        )
        pending_chunks += len(chunks)

        if pending_chunks >= BATCH_SIZE:
            flush()

    # Flush the tail before returning, so the caller's per-repo save_state
    # checkpoint only ever records files whose vectors are already written.
    flush()

    return repo_files


# Per-repo cleanup deleting more than half the indexed files, and at least this
# many, is held back unless --allow-mass-delete is given.
MASS_DELETE_MIN = 50


def main():
    parser = argparse.ArgumentParser(description="Index Git repositories into Qdrant")
    parser.add_argument(
        "--config",
        default=os.environ.get("INDEXER_CONFIG"),
        required="INDEXER_CONFIG" not in os.environ,
        help="Path to the repos config file (default: $INDEXER_CONFIG)",
    )
    parser.add_argument(
        "--force", action="store_true", help="Re-embed every file"
    )
    parser.add_argument("--dry-run", action="store_true", help="No writes to Qdrant")
    parser.add_argument(
        "--allow-mass-delete",
        action="store_true",
        help=(
            f"Delete even when a repo would lose more than half of its indexed "
            f"files (and at least {MASS_DELETE_MIN})"
        ),
    )
    args = parser.parse_args()

    qdrant_url = os.environ.get("QDRANT_URL")
    if not qdrant_url:
        print("Error: QDRANT_URL environment variable is required")
        sys.exit(1)

    config_path = Path(args.config)

    cfg = load_config(args.config)
    repos_base = cfg["repos_base"]
    repos = cfg["repos"]
    collection_name = cfg["qdrant_collection"]

    # Apply per-config embedding by overriding the module-level defaults that
    # ensure_collection()/index_repo() read. Reassigning the globals keeps the
    # change minimal (no signature churn) and backwards compatible.
    global EMBEDDING_MODEL, VECTOR_SIZE, VECTOR_NAME, BATCH_SIZE
    EMBEDDING_MODEL = cfg["embedding_model"]
    VECTOR_SIZE = cfg["vector_size"]
    VECTOR_NAME = cfg["vector_name"]
    try:
        providers, default_batch = select_providers(os.environ.get("INDEXER_ACCEL"))
    except ValueError as exc:
        print(f"Error: {exc}")
        sys.exit(1)
    BATCH_SIZE = cfg.get("batch_size") or default_batch

    # State file is per-config so multiple configs (work + public) don't
    # fight over a single state JSON. Use the config stem so
    # repos-work.yaml -> .index_repos_state_work.json,
    # repos-public.yaml -> .index_repos_state_public.json,
    # legacy repos.yaml -> .index_repos_state.json (backwards compat).
    #
    # INDEXER_STATE_DIR puts state outside the indexed tree. Beside the config
    # it sat inside the repos the watchers poll, so every save looked like a
    # source change and started another full run.
    state_dir = Path(os.environ.get("INDEXER_STATE_DIR") or config_path.parent)
    stem = config_path.stem
    if stem == "repos":
        state_file = state_dir / ".index_repos_state.json"
    elif stem.startswith("repos-"):
        suffix = stem[len("repos-"):]
        state_file = state_dir / f".index_repos_state_{suffix}.json"
    else:
        state_file = state_dir / f".index_repos_state_{stem}.json"

    print(f"Repos base: {repos_base}")
    print(f"Repos: {len(repos)}")
    print(f"Qdrant: {qdrant_url}")
    print(f"Collection: {collection_name}")
    print(f"State file: {state_file}")
    print(f"Model: {EMBEDDING_MODEL}")
    if args.force:
        print("Mode: FULL RE-INDEX (--force)")
    if args.dry_run:
        print("Mode: DRY RUN (no writes)")
    print()

    # A wrong mount makes every repo look gone, and cleanup would then delete
    # all of their points. Refuse to run rather than treat that as a real change.
    if not repos_base.is_dir():
        print(f"Error: repos_base does not exist: {repos_base}")
        sys.exit(1)
    missing = [r for r in repos if not (repos_base / r).exists()]
    if len(missing) == len(repos):
        print(f"Error: none of the configured repos exist under {repos_base}")
        sys.exit(1)
    if missing:
        print(f"WARNING: Missing repos (state kept, not cleaned up): {', '.join(missing)}")
        print()

    # Initialize
    # Explicit timeout: the client default is 5s, which a per-file delete of a
    # large point set can exceed whenever another indexer is hitting the same
    # Qdrant. The work and public watchers now overlap where they used to
    # serialise, so that ceiling became reachable and aborted whole runs.
    client = QdrantClient(url=qdrant_url, timeout=120)
    ensure_collection(client, collection_name)
    pipeline = EmbeddingPipeline(EMBEDDING_MODEL, providers, cfg["max_tokens"])

    print(f"Providers: {providers}")
    print(f"Batch size: {BATCH_SIZE}")
    print()

    lock = None if args.dry_run else lock_state(state_file)  # held until exit
    prev_state = load_state(state_file)
    if args.force:
        # Blank the hashes instead of dropping the entries: every file is
        # re-embedded, but the chunk counts still say which old points to
        # delete for files that shrank or are gone.
        prev_state = {k: {**v, "hash": ""} for k, v in prev_state.items()}
    new_state = {}
    # What is on disk, so unchanged state is never rewritten. None forces the
    # first write when --force has changed the entries.
    last_saved = None if args.force else prev_state
    stats = {"skipped": 0, "indexed": 0, "unchanged": 0, "errors": 0, "chunks": 0,
             "minified": 0}
    current_keys = set()

    # Index repos from repos_base, smallest first.
    #
    # The loop is sequential, so one large repo blocks every smaller one behind
    # it: platform is ~11k files, which made the other 22 repos wait most of an
    # hour to see their own changes land. Ordering smallest-first does not make
    # the run shorter, but it means a small repo's edits are searchable in
    # minutes instead of after the big walk finishes.
    #
    # Size is estimated from the previous state file, whose keys are
    # "<repo>::<relpath>" and which is already in memory — no extra walk. Repos
    # absent from it sort first: they are new or have never been indexed, and
    # both cases want prompt attention rather than being queued behind platform.
    repo_file_counts = {}
    for state_key in prev_state:
        known_repo = state_key.split("::", 1)[0]
        repo_file_counts[known_repo] = repo_file_counts.get(known_repo, 0) + 1
    repos = sorted(repos, key=lambda name: repo_file_counts.get(name, 0))

    # Missing repos are dropped here so they fall outside active_repos below and
    # keep their state, like repos that are not in the config.
    repos = [r for r in repos if (repos_base / r).exists()]
    # Repos whose git listing failed; treated like missing repos so their
    # state is kept and none of their points are deleted.
    unlisted = set()

    for repo_name in repos:
        repo_path = repos_base / repo_name

        print(f"[{repo_name}]")
        try:
            repo_files = index_repo(
                repo_name,
                repo_path,
                cfg,
                pipeline,
                client,
                prev_state,
                new_state,
                stats,
                current_keys,
                args.dry_run,
                collection_name,
            )
        except GitListingError as e:
            print(f"  WARNING: git ls-files failed ({e}); skipping {repo_name} this run")
            unlisted.add(repo_name)
            continue
        if repo_files:
            print(f"  {repo_files} files indexed")
        else:
            print(f"  (no changes)")

        # Checkpoint after each repo so a long (~79 min, 678k-chunk) build that
        # dies partway resumes from the last completed repo instead of zero.
        # The checkpoint overlays prev_state: repos not reached yet, and deleted
        # files whose points the cleanup pass has not removed yet, must survive
        # an interrupted run. Saving new_state alone made the next run re-embed
        # every unreached repo and orphan the deleted files' points.
        if not args.dry_run:
            checkpoint = {**prev_state, **new_state}
            if checkpoint != last_saved:
                save_state(checkpoint, state_file)
                last_saved = checkpoint

    # Clean up deleted files — only from repos in the current config.
    # Files from repos NOT in the config are preserved so that running
    # a subset of repos never deletes data from the others.
    active_repos = set(repos) - unlisted
    prev_active = {k for k in prev_state if k.split("::", 1)[0] in active_repos}
    deleted = prev_active - current_keys

    # Circuit breaker: a repo losing most of its files at once is far more
    # likely a bad checkout or mount than a real change. Keep its state so the
    # points are not orphaned and the next run can still clean them up.
    if not args.allow_mass_delete:
        for repo_name in sorted(active_repos):
            prev_repo = {k for k in prev_active if k.split("::", 1)[0] == repo_name}
            gone = {k for k in deleted if k.split("::", 1)[0] == repo_name}
            if len(gone) >= MASS_DELETE_MIN and len(gone) * 2 > len(prev_repo):
                print(
                    f"WARNING: [{repo_name}] would delete {len(gone)} of "
                    f"{len(prev_repo)} indexed files; skipping deletions. "
                    f"Re-run with --allow-mass-delete if this is intended."
                )
                deleted -= gone
                for key in gone:
                    new_state[key] = prev_state[key]

    for del_key in deleted:
        old = prev_state[del_key]
        parts = del_key.split("::", 1)
        if len(parts) == 2:
            repo_name, rel_str = parts
            old_ids = [
                make_point_id(repo_name, rel_str, i)
                for i in range(old.get("chunks", 0))
            ]
            if old_ids and not args.dry_run:
                client.delete(collection_name=collection_name, points_selector=old_ids)
        print(f"  DELETED {del_key}")

    # Carry forward state for repos not in current config
    for key, value in prev_state.items():
        if key.split("::", 1)[0] not in active_repos:
            new_state[key] = value

    if not args.dry_run and new_state != last_saved:
        save_state(new_state, state_file)

    # Summary
    print()
    print("--- Summary ---")
    print(f"Indexed:   {stats['indexed']} files ({stats['chunks']} chunks)")
    print(f"Unchanged: {stats['unchanged']} files")
    print(f"Skipped:   {stats['skipped']} files ({stats['minified']} minified)")
    print(f"Errors:    {stats['errors']} files")
    print(f"Deleted:   {len(deleted)} files")

    info = client.get_collection(collection_name)
    print(f"Collection '{collection_name}': {info.points_count} points")


if __name__ == "__main__":
    main()
