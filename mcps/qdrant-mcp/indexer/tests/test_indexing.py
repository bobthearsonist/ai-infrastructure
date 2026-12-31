"""Indexer and watcher behaviour against an in-memory Qdrant.

Needs the indexer's dependencies, so run it in the CPU image (see the README).
"""

import contextlib
import gc
import io
import json
import multiprocessing
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import index_obsidian  # noqa: E402
import index_repos  # noqa: E402
import run_state  # noqa: E402
import watcher  # noqa: E402

NOTE = "Long enough that the vault chunker does not drop it. " * 3  # one chunk


class FakeQdrant:
    def __init__(self):
        self.points = {}

    def get_collections(self):
        return SimpleNamespace(collections=[SimpleNamespace(name=n) for n in ("test", "work", "personal")])

    def upsert(self, collection_name, points):
        self.points.update({(collection_name, p.id): p.payload["metadata"]["file_path"] for p in points})

    def delete(self, collection_name, points_selector):
        if collection_name not in [c.name for c in self.get_collections().collections]:
            raise ValueError(f"Collection {collection_name} not found")
        for point_id in points_selector:
            self.points.pop((collection_name, point_id), None)

    def get_collection(self, name):
        return SimpleNamespace(points_count=len(self.points))

    def counts(self, collection="test"):
        files = [f for (c, _), f in self.points.items() if c == collection]
        return {f: files.count(f) for f in files}


class FakePipeline:
    """One chunk per line; records which texts were embedded."""

    embedded = []

    def __init__(self, *args, **kwargs):
        self.chunker = SimpleNamespace(chunk=lambda text, language: text.split("\n"))
        self.embedder = self

    def passage_embed(self, texts, batch_size):
        self.embedded.extend(texts)
        return [np.zeros(3) for _ in texts]


def hold_lock(path, ready, release):
    lock = run_state.lock_state(Path(path))
    ready.set()
    release.wait(10)
    lock.close()


class IndexerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repos" / "app"
        self.repo.mkdir(parents=True)
        self.state = self.root / "state" / ".index_repos_state_test.json"
        self.state.parent.mkdir()
        example = Path(index_repos.__file__).with_name("repos-public.yaml.example")
        cfg = yaml.safe_load(example.read_text())
        cfg.update(repos_base=str(self.root / "repos"), repos=["app"], qdrant_collection="test")
        self.config = self.root / "repos-test.yaml"
        self.config.write_text(yaml.safe_dump(cfg))
        self.qdrant = FakeQdrant()
        FakePipeline.embedded = []

    def run_indexer(self, *args, accel="cpu"):
        env = {
            "INDEXER_STATE_DIR": str(self.state.parent),
            "INDEXER_CONFIG": str(self.config),
            "INDEXER_ACCEL": accel,
            "QDRANT_URL": "http://unused",
        }
        self.out = io.StringIO()
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(sys, "argv", ["index_repos.py", *args]),
            mock.patch.object(index_repos, "QdrantClient", lambda **kw: self.qdrant),
            mock.patch.object(index_repos, "EmbeddingPipeline", FakePipeline),
            contextlib.redirect_stdout(self.out),
        ):
            index_repos.main()

    def test_force_removes_points_of_deleted_and_shrunk_files(self):
        (self.repo / "big.py").write_text("a\nb\nc\nd")
        (self.repo / "gone.py").write_text("a\nb")
        self.run_indexer()
        self.assertEqual(self.qdrant.counts(), {"big.py": 4, "gone.py": 2})
        (self.repo / "gone.py").unlink()
        (self.repo / "big.py").write_text("a")
        self.run_indexer("--force")
        self.assertEqual(self.qdrant.counts(), {"big.py": 1})

    def test_force_re_embeds_unchanged_files_and_a_normal_run_does_not(self):
        (self.repo / "same.py").write_text("a")
        self.run_indexer()
        self.run_indexer()
        self.assertEqual(len(FakePipeline.embedded), 1)
        self.run_indexer("--force")
        self.assertEqual(len(FakePipeline.embedded), 2)
        self.run_indexer()
        self.assertEqual(len(FakePipeline.embedded), 2)

    def test_unchanged_file_is_not_read_again(self):
        (self.repo / "a.py").write_text("alpha line one\nbeta line two")
        self.run_indexer()
        with mock.patch.object(index_repos, "file_hash") as file_hash:
            self.run_indexer()
        file_hash.assert_not_called()

    def test_same_size_edit_with_a_new_mtime_is_embedded(self):
        source = self.repo / "a.py"
        source.write_text("alpha line one")
        self.run_indexer()
        before = source.stat()
        source.write_text("gamma line two")
        os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
        FakePipeline.embedded.clear()
        self.run_indexer()
        self.assertEqual(len(FakePipeline.embedded), 1)
        self.assertIn("gamma line two", FakePipeline.embedded[0])

    def test_touched_file_is_hashed_once_then_skipped(self):
        source = self.repo / "a.py"
        source.write_text("alpha line one")
        self.run_indexer()
        before = source.stat()
        os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
        FakePipeline.embedded.clear()
        with mock.patch.object(index_repos, "file_hash", side_effect=index_repos.file_hash) as file_hash:
            self.run_indexer()
            self.run_indexer()
        self.assertEqual(file_hash.call_count, 1)
        self.assertEqual(FakePipeline.embedded, [])

    def test_file_missed_by_a_forced_run_is_embedded_by_the_next_one(self):
        (self.repo / "a.py").write_text("a")
        self.run_indexer()
        with mock.patch.object(FakePipeline, "passage_embed", side_effect=RuntimeError):
            self.run_indexer("--force")
        gc.collect()  # the exception keeps the first run, and so its lock, alive in this process
        self.run_indexer()
        self.assertEqual(self.qdrant.counts(), {"a.py": 1})
        self.assertEqual(len(FakePipeline.embedded), 2)

    def test_file_that_fails_keeps_its_points_tracked(self):
        (self.repo / "a.py").write_text("a\nb\nc")
        self.run_indexer()
        (self.repo / "a.py").write_text("x")
        with mock.patch.object(FakePipeline, "passage_embed", side_effect=RuntimeError):
            self.run_indexer()
        gc.collect()
        self.run_indexer()
        self.assertEqual(self.qdrant.counts(), {"a.py": 1})

    def run_vault(self, routing, **kwargs):
        example = Path(index_repos.__file__).with_name("indexer.yaml.example")
        cfg = yaml.safe_load(example.read_text())
        cfg.update(
            collections=["work", "personal"], routing=routing, skip_unrouted=False,
            default_collection="personal", qdrant_url="http://unused",
        )
        with (
            mock.patch.object(index_obsidian, "get_vault_path", lambda: self.repo),
            mock.patch.object(index_obsidian, "QdrantClient", lambda **kw: self.qdrant),
            mock.patch.object(index_obsidian, "TextEmbedding", FakePipeline),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            index_obsidian.Indexer(cfg, state_file=str(self.state)).run(**kwargs)

    def test_rerouted_note_moves_collection(self):
        (self.repo / "Recipes").mkdir()
        (self.repo / "Recipes" / "a.md").write_text(NOTE)
        for kwargs in ({}, {"force": True}):
            with self.subTest(**kwargs):
                self.run_vault({"work": ["Projects"]})
                self.assertEqual(self.qdrant.counts("personal"), {"Recipes/a.md": 1})
                self.run_vault({"work": ["Projects", "Recipes"]}, **kwargs)
                self.assertEqual(self.qdrant.counts("personal"), {})
                self.assertEqual(self.qdrant.counts("work"), {"Recipes/a.md": 1})

    def test_note_moves_out_of_a_collection_that_is_gone(self):
        (self.repo / "a.md").write_text(NOTE)
        self.run_vault({"work": []})
        state = json.loads(self.state.read_text())
        state["a.md"]["collection"] = "dropped"
        self.state.write_text(json.dumps(state))
        self.run_vault({"work": []})
        self.assertEqual(json.loads(self.state.read_text())["a.md"]["collection"], "personal")

    def test_forced_run_that_dies_early_is_retried(self):
        (self.repo / "a.md").write_text(NOTE)
        (self.repo / "a.py").write_text("a")
        for run, force in ((self.run_indexer, ["--force"]), (self.run_vault, [])):
            args = [{"work": []}] if run == self.run_vault else []
            kwargs = {"force": True} if run == self.run_vault else {}
            self.state.unlink(missing_ok=True)
            self.qdrant.points = {}
            run(*args)
            before = len(self.qdrant.points)
            with mock.patch.object(self.qdrant, "upsert", side_effect=RuntimeError):
                try:
                    run(*args, *force, **kwargs)
                except RuntimeError:
                    pass
            gc.collect()
            run(*args)
            self.assertEqual(len(self.qdrant.points), before, run.__name__)

    def test_deleted_and_emptied_notes_lose_their_points(self):
        for name in ("gone.md", "emptied.md", "kept.md"):
            (self.repo / name).write_text(NOTE)
        self.run_vault({"work": []})
        (self.repo / "gone.md").unlink()
        (self.repo / "emptied.md").write_text("")
        self.run_vault({"work": []}, force=True)
        self.assertEqual(self.qdrant.counts("personal"), {"kept.md": 1})

    def test_dry_run_writes_nothing(self):
        (self.repo / "a.py").write_text("a")
        self.run_indexer("--dry-run")
        self.assertEqual(self.qdrant.points, {})
        self.assertEqual(list(self.state.parent.iterdir()), [])

    def test_second_run_waits_for_the_first(self):
        ctx = multiprocessing.get_context("fork")
        ready, release = ctx.Event(), ctx.Event()
        holder = ctx.Process(target=hold_lock, args=(str(self.state), ready, release))
        holder.start()
        self.assertTrue(ready.wait(10))
        got = ctx.Event()
        waiter_release = ctx.Event()
        waiter = ctx.Process(target=hold_lock, args=(str(self.state), got, waiter_release))
        waiter.start()
        self.assertFalse(got.wait(0.5), "second run did not wait")
        holder.kill()  # a crash must free the lock too
        self.assertTrue(got.wait(10), "lock was not released")
        waiter_release.set()
        waiter.join(10)
        holder.join(10)

    def test_unset_or_unknown_hardware_stops_the_run(self):
        for accel in ("", "gpu"):
            with self.assertRaises(SystemExit) as caught:
                self.run_indexer(accel=accel)
            self.assertEqual(caught.exception.code, 1)
            self.assertIn("INDEXER_ACCEL must be", self.out.getvalue())

    def test_provider_that_did_not_start_is_an_error(self):
        cpu = SimpleNamespace(get_providers=lambda: ["CPUExecutionProvider"])
        index_repos.require_provider(cpu, index_repos.select_providers("cpu")[0])
        for accel in ("nvidia", "intel"):
            with self.assertRaisesRegex(RuntimeError, "did not start"):
                index_repos.require_provider(cpu, index_repos.select_providers(accel)[0])

    def test_file_symlinks_are_seen_by_the_indexer_that_reads_them(self):
        (self.root / "outside.md").write_text("x")
        (self.repo / "link.md").symlink_to(self.root / "outside.md")
        (self.repo / "real.md").write_text("x")
        repo_cfg = yaml.safe_load(self.config.read_text())
        example = Path(index_repos.__file__).with_name("indexer.yaml.example")
        vault_cfg = yaml.safe_load(example.read_text())
        vault_cfg.update(skip_unrouted=False, default_collection="notes")
        for cfg, expected in ((repo_cfg, {"real.md"}), (vault_cfg, {"real.md", "link.md"})):
            flt = watcher._build_file_filter(cfg, set(), set())
            found = {Path(p).name for p in watcher.take_snapshot([self.repo], flt)}
            self.assertEqual(found, expected, flt.description)


if __name__ == "__main__":
    unittest.main()
