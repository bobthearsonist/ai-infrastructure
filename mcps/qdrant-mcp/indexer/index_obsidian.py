#!/usr/bin/env python3
"""Index Obsidian vault into Qdrant collections (work/personal).

Usage:
    python index_obsidian.py --config path/to/indexer.yaml [--force] [--dry-run]

The --config argument is required. See indexer.yaml.example for template.
All configuration must be explicit - no defaults are applied.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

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

from filters import vault_name_indexable, vault_route, vault_skipped
from run_state import keep_failed, lock_state, mark_stale

# Required top-level keys
REQUIRED_KEYS = [
    "qdrant_url",
    "collections",
    "routing",
    "skip_dirs",
    "skip_unrouted",
    "embedding",
]

# Required embedding keys
REQUIRED_EMBEDDING_KEYS = [
    "model",
    "vector_size",
    "vector_name",
    "max_chunk_chars",
]

UPSERT_BATCH_SIZE = 100


# Deleting more than half the indexed files, and at least this many, in one
# run is held back unless --allow-mass-delete is given.
MASS_DELETE_MIN = 50


def load_config(config_path: str | None) -> dict[str, Any]:
    """Load configuration from YAML file. All keys must be explicitly configured."""
    if config_path is None:
        print("Error: --config is required. See indexer.yaml.example for template.")
        sys.exit(1)

    config_file = Path(config_path)
    if not config_file.exists():
        print(f"Error: Config file not found: {config_path}")
        sys.exit(1)

    with open(config_file) as f:
        config = yaml.safe_load(f)

    # Validate all required top-level keys
    missing = [k for k in REQUIRED_KEYS if k not in config]
    if missing:
        print(f"Error: Missing required config keys: {', '.join(missing)}")
        sys.exit(1)

    # Validate embedding section
    emb = config.get("embedding", {})
    missing_emb = [k for k in REQUIRED_EMBEDDING_KEYS if k not in emb]
    if missing_emb:
        print(f"Error: Missing required embedding keys: {', '.join(missing_emb)}")
        sys.exit(1)

    # If skip_unrouted is false, default_collection is required
    if not config["skip_unrouted"] and "default_collection" not in config:
        print("Error: 'default_collection' is required when 'skip_unrouted' is false")
        sys.exit(1)

    return config


def get_vault_path() -> Path:
    """Get vault path from VAULT_PATH env var.

    In Docker, vault is mounted at /vault regardless of env var value.
    Check for /vault first (Docker), then use VAULT_PATH env var.
    Error if neither is available.
    """
    vault_mount = Path("/vault")
    if vault_mount.is_dir() and any(vault_mount.iterdir()):
        return vault_mount

    vault_path = os.environ.get("VAULT_PATH")
    if not vault_path:
        print("Error: VAULT_PATH environment variable is required")
        print("Set it in ~/ai/local.yaml and run via run.sh, or set it directly")
        sys.exit(1)

    return Path(os.path.expandvars(os.path.expanduser(vault_path)))


class Indexer:
    """Obsidian vault indexer with configurable routing."""

    def __init__(self, config: dict[str, Any], state_file: str | None = None):
        self.config = config
        self.vault_path = get_vault_path()
        self.qdrant_url = config["qdrant_url"]
        self.collections = config["collections"]
        self.routing = config["routing"]
        self.skip_dirs = set(config["skip_dirs"])
        self.skip_unrouted = config["skip_unrouted"]
        self.default_collection = config.get(
            "default_collection"
        )  # None if skip_unrouted=true

        emb = config["embedding"]
        self.embedding_model = emb["model"]
        self.vector_size = emb["vector_size"]
        self.vector_name = emb["vector_name"]
        self.max_chunk_chars = emb["max_chunk_chars"]

        # State file defaults to .index_state.json (the live watcher's state).
        # An explicit override lets a parallel/migration build use an isolated
        # state file so it never clobbers the watcher's incremental tracking
        # (the obsidian indexer otherwise hardcodes a single shared state file,
        # unlike index_repos.py which derives it from the config stem).
        # INDEXER_STATE_DIR keeps the default out of the source tree, which the
        # repo watchers poll: a save there looks like a code change to them.
        state_dir = Path(os.environ.get("INDEXER_STATE_DIR") or Path(__file__).parent)
        self.state_file = (
            Path(state_file) if state_file else state_dir / ".index_state.json"
        )

    def should_skip(self, rel_path: Path) -> bool:
        """Return True if the file should be excluded from indexing."""
        return vault_skipped(rel_path, self.skip_dirs)

    def route_collection(self, rel_path: Path) -> str | None:
        """Determine which collection a file belongs to based on its path."""
        return vault_route(rel_path, self.config)

    @staticmethod
    def file_hash(path: Path) -> str:
        """Return MD5 hex digest of file contents."""
        return hashlib.md5(path.read_bytes()).hexdigest()

    @staticmethod
    def extract_title(content: str, filename: str) -> str:
        """Extract title from first H1 heading or fall back to filename."""
        m = re.match(r"^#\s+(.+)", content)
        if m:
            return m.group(1).strip()
        return filename.replace(".md", "")

    def chunk_markdown(self, content: str) -> list[str]:
        """Split markdown into chunks, preferring header boundaries."""
        max_chars = self.max_chunk_chars
        sections = re.split(r"(?=^#{1,3}\s)", content, flags=re.MULTILINE)
        chunks = []

        for section in sections:
            section = section.strip()
            if not section:
                continue

            if len(section) <= max_chars:
                chunks.append(section)
            else:
                paragraphs = re.split(r"\n\n+", section)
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

        # Hard size cap: header+paragraph splitting can still leave a single
        # oversized blob (pasted logs, base64, a wide no-blank-line table). An
        # over-limit chunk produces an enormous O(seq^2) attention allocation
        # that OOMs the embedder (observed 12-38GB buffer requests on nomic).
        # MiniLM hid this by silently truncating at 256 tokens; nomic does not.
        final = []
        for chunk in chunks:
            if len(chunk) <= max_chars:
                final.append(chunk)
            else:
                final.extend(self._hard_split(chunk, max_chars))

        return [c for c in final if len(c.strip()) > 30]

    @staticmethod
    def _hard_split(text: str, max_chars: int) -> list[str]:
        """Last-resort split so no chunk exceeds max_chars, even with no
        paragraph breaks. Prefers line boundaries; hard-slices any single line
        longer than max_chars."""
        out: list[str] = []
        current = ""
        for line in text.split("\n"):
            while len(line) > max_chars:
                if current:
                    out.append(current)
                    current = ""
                out.append(line[:max_chars])
                line = line[max_chars:]
            if current and len(current) + len(line) + 1 > max_chars:
                out.append(current)
                current = line
            else:
                current = f"{current}\n{line}" if current else line
        if current:
            out.append(current)
        return out

    def load_state(self) -> dict:
        """Load previous indexing state (file hashes). A missing or unparseable
        file is empty state: save_state writes in place, so a kill mid-write
        can truncate it, and raising would fail every later run."""
        if not self.state_file.exists():
            return {}
        try:
            return json.loads(self.state_file.read_text())
        except json.JSONDecodeError as exc:
            print(f"WARNING: unreadable state file {self.state_file} ({exc}); starting empty")
            return {}

    def save_state(self, state: dict):
        """Persist indexing state."""
        self.state_file.write_text(json.dumps(state, indent=2))

    @staticmethod
    def make_point_id(file_path: str, chunk_index: int) -> str:
        """Generate a deterministic UUID for a chunk."""
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{file_path}::{chunk_index}"))

    def ensure_collection(self, client: QdrantClient, name: str):
        """Create collection if it doesn't exist, using named vectors."""
        collections = [c.name for c in client.get_collections().collections]
        if name not in collections:
            client.create_collection(
                collection_name=name,
                vectors_config={
                    self.vector_name: VectorParams(
                        size=self.vector_size,
                        distance=Distance.COSINE,
                        on_disk=True,
                    ),
                },
                # Keep vectors + the HNSW graph memory-mapped on disk rather
                # than RAM-resident, so collections don't pin host RAM.
                hnsw_config=HnswConfigDiff(on_disk=True),
                optimizers_config=OptimizersConfigDiff(memmap_threshold=20000),
            )
            print(f"  Created collection: {name}")

    def run(
        self,
        force: bool = False,
        dry_run: bool = False,
        allow_mass_delete: bool = False,
    ):
        """Run the indexing process."""
        if not self.vault_path.exists():
            print(f"Vault not found at {self.vault_path}")
            sys.exit(1)

        print(f"Vault: {self.vault_path}")
        print(f"Qdrant: {self.qdrant_url}")
        print(f"Collections: {', '.join(self.collections)}")
        print(f"Model: {self.embedding_model}")
        print(f"Skip unrouted: {self.skip_unrouted}")
        if force:
            print("Mode: FULL RE-INDEX (--force)")
        if dry_run:
            print("Mode: DRY RUN (no writes)")
        print()

        # Initialize
        client = QdrantClient(url=self.qdrant_url)
        # Loaded on the first file that needs embedding: a run where nothing
        # changed never pays for the model.
        embedder = None

        for collection in self.collections:
            self.ensure_collection(client, collection)
        existing = {c.name for c in client.get_collections().collections}

        lock = None if dry_run else lock_state(self.state_file)  # held until exit
        prev_state = self.load_state()
        if force:
            prev_state = mark_stale(prev_state)
            if not dry_run:
                self.save_state(prev_state)  # a run that dies early still re-embeds
        new_state = {}
        stats = {
            "skipped": 0,
            "indexed": 0,
            "unchanged": 0,
            "errors": 0,
            "chunks": 0,
            "unrouted": 0,
        }

        # Collect all markdown-name paths. rglob("*.md") matches both files
        # AND directories by name — Obsidian's "note-as-folder" pattern
        # creates directories ending in `.md` (containing the note plus
        # attachments). We log + skip non-files defensively so a future
        # vault corruption surfaces in the logs instead of crashing
        # file_hash() with IsADirectoryError.
        md_paths = sorted(
            p for p in self.vault_path.rglob("*.md") if vault_name_indexable(p.name)
        )
        print(f"Found {len(md_paths)} markdown name matches")

        # Track which files still exist (for cleanup)
        current_files = set()

        for md_file in md_paths:
            if not md_file.is_file():
                print(
                    f"  WARNING: skipping non-file path that matched .md filter: {md_file}"
                )
                continue

            rel = md_file.relative_to(self.vault_path)

            if self.should_skip(rel):
                stats["skipped"] += 1
                continue

            rel_str = str(rel)
            collection = self.route_collection(rel)

            if collection is None:
                stats["unrouted"] += 1
                continue

            current_files.add(rel_str)

            # A new route counts as a change, so the note moves collection.
            h = self.file_hash(md_file)
            prev = prev_state.get(rel_str)
            if prev and prev["hash"] == h and prev.get("collection", collection) == collection:
                new_state[rel_str] = prev
                stats["unchanged"] += 1
                continue

            # Read and chunk
            try:
                content = md_file.read_text(encoding="utf-8", errors="replace")
            except Exception as e:
                print(f"  ERROR reading {rel}: {e}")
                stats["errors"] += 1
                continue

            title = self.extract_title(content, md_file.name)
            chunks = self.chunk_markdown(content)

            if not chunks:
                # An emptied note is cleaned up like a deleted one.
                current_files.discard(rel_str)
                stats["skipped"] += 1
                continue

            # Generate embeddings
            texts = [f"{title}\n\n{chunk}" for chunk in chunks]
            if embedder is None:
                embedder = TextEmbedding(model_name=self.embedding_model)
            try:
                # Cap batch size: FastEmbed defaults to 256, so a large note
                # (many chunks) would embed them all in one call and spike
                # memory — on GPU that OOMs VRAM for big notes. 16 keeps the
                # per-call footprint bounded regardless of note size.
                vectors = list(embedder.passage_embed(texts, batch_size=16))
            except Exception as e:
                print(f"  ERROR embedding {rel}: {e}")
                stats["errors"] += 1
                continue

            # Build points
            points = []
            for i, (chunk, vector) in enumerate(zip(chunks, vectors)):
                point_id = self.make_point_id(rel_str, i)
                points.append(
                    PointStruct(
                        id=point_id,
                        vector={self.vector_name: vector.tolist()},
                        payload={
                            "document": chunk,
                            "metadata": {
                                "file_path": rel_str,
                                "title": title,
                                "chunk_index": i,
                                "total_chunks": len(chunks),
                                "collection": collection,
                                "folder": str(rel.parent),
                                "last_modified": datetime.fromtimestamp(
                                    md_file.stat().st_mtime, tz=timezone.utc
                                ).isoformat(),
                            },
                        },
                    )
                )

            if not dry_run:
                # Delete old points for this file first
                old_chunk_count = prev_state.get(rel_str, {}).get("chunks", 0)
                old_collection = prev_state.get(rel_str, {}).get("collection", collection)
                if old_chunk_count > 0 and old_collection in existing:
                    old_ids = [
                        self.make_point_id(rel_str, i) for i in range(old_chunk_count)
                    ]
                    client.delete(
                        collection_name=old_collection, points_selector=old_ids
                    )

                # Bound request size for unusually large notes. Qdrant rejects
                # HTTP payloads over 32 MiB, while a file can produce thousands
                # of vector-bearing points even with small text chunks.
                for start in range(0, len(points), UPSERT_BATCH_SIZE):
                    client.upsert(
                        collection_name=collection,
                        points=points[start : start + UPSERT_BATCH_SIZE],
                    )

            new_state[rel_str] = {
                "hash": h,
                "chunks": len(chunks),
                "collection": collection,
            }
            stats["indexed"] += 1
            stats["chunks"] += len(chunks)
            print(f"  [{collection}] {rel} ({len(chunks)} chunks)")

            # Checkpoint state per-file so a killed run (e.g. an OOM during a
            # large 768d full re-embed) resumes instead of restarting: the next
            # pass sees completed files as unchanged and skips re-embedding them.
            # Overlaid on prev_state so files this run has not reached yet keep
            # their entries; without them the next run re-embeds them all.
            if not dry_run:
                self.save_state({**prev_state, **new_state})

        # An empty or wrong vault (e.g. a bind mount whose source is missing)
        # would otherwise read as every note being deleted.
        if prev_state and not current_files:
            print(
                f"Error: no indexable markdown files found in {self.vault_path} "
                f"but {len(prev_state)} are in the state file; refusing to delete"
            )
            sys.exit(1)

        # Clean up deleted files
        deleted = set(prev_state.keys()) - current_files

        # Circuit breaker: losing most of the vault at once is far more likely a
        # wrong or damaged vault than a real change. Keep the state so the points
        # are not orphaned and a later run can still clean them up.
        if (
            not allow_mass_delete
            and len(deleted) >= MASS_DELETE_MIN
            and len(deleted) * 2 > len(prev_state)
        ):
            print(
                f"WARNING: would delete {len(deleted)} of {len(prev_state)} indexed "
                f"files; skipping deletions. "
                f"Re-run with --allow-mass-delete if this is intended."
            )
            for key in deleted:
                new_state[key] = prev_state[key]
            deleted = set()

        for del_file in deleted:
            old = prev_state[del_file]
            old_collection = old.get("collection")
            if not old_collection:
                print(
                    f"  WARNING: No collection stored for {del_file}, skipping cleanup"
                )
                continue
            old_ids = [
                self.make_point_id(del_file, i) for i in range(old.get("chunks", 0))
            ]
            if old_ids and old_collection in existing and not dry_run:
                client.delete(
                    collection_name=old_collection,
                    points_selector=old_ids,
                )
            print(f"  DELETED {del_file}")

        new_state.update(keep_failed(prev_state, new_state, current_files))

        # Skip the write when nothing changed. --force changed prev_state from
        # what is on disk, so always write then.
        if not dry_run and (force or new_state != prev_state):
            self.save_state(new_state)

        # Summary
        print()
        print("--- Summary ---")
        print(f"Indexed:   {stats['indexed']} files ({stats['chunks']} chunks)")
        print(f"Unchanged: {stats['unchanged']} files")
        print(f"Skipped:   {stats['skipped']} files")
        print(f"Unrouted:  {stats['unrouted']} files")
        print(f"Errors:    {stats['errors']} files")
        print(f"Deleted:   {len(deleted)} files")

        # Collection stats
        for name in self.collections:
            info = client.get_collection(name)
            print(f"Collection '{name}': {info.points_count} points")


def main():
    parser = argparse.ArgumentParser(description="Index Obsidian vault into Qdrant")
    parser.add_argument("--config", "-c", help="Path to indexer.yaml config file")
    parser.add_argument(
        "--force", "-f", action="store_true", help="Re-embed every note"
    )
    parser.add_argument(
        "--dry-run", "-n", action="store_true", help="Preview without writing"
    )
    parser.add_argument(
        "--state-file",
        help="Override the state file path (default: .index_state.json). "
        "Use a distinct path for a parallel/migration build so it doesn't "
        "clobber the live watcher's state.",
    )
    parser.add_argument(
        "--allow-mass-delete",
        action="store_true",
        help=f"Delete even when more than half of the indexed files (and at "
        f"least {MASS_DELETE_MIN}) would be removed",
    )
    args = parser.parse_args()

    config = load_config(args.config)
    indexer = Indexer(config, state_file=args.state_file)
    indexer.run(
        force=args.force,
        dry_run=args.dry_run,
        allow_mass_delete=args.allow_mass_delete,
    )


if __name__ == "__main__":
    main()
