#!/usr/bin/env python3
"""Check that the memory server keeps every write it confirms when calls overlap.

Runs inside a throwaway container of the image under test, with no volume
mounted, so it cannot reach a real store:

    docker build -t memory-mcp-test .
    docker run --rm -i --entrypoint /app/.venv/bin/python memory-mcp-test - < tests/test_overlapping_writes.py

It starts mcp-proxy with the image's own server config and talks to it over SSE,
as the gateways do. Gateways share one upstream session, so one client with many
overlapping calls is the normal case; several clients cover several gateways.

A write is LOST when the server answered without an error and the change is not
in the file. Exits 1 if any write is lost, any call fails, or the file is damaged.
"""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.request
from contextlib import AsyncExitStack
from pathlib import Path

from mcp import ClientSession
from mcp.client.sse import sse_client

CONFIG = "/config/servers.json"
STORE = Path(json.load(open(CONFIG))["mcpServers"]["memory"]["env"]["MEMORY_FILE_PATH"])
BASE = "http://127.0.0.1:7040"


def entity(name, observations=("seed",)):
    return {"type": "entity", "name": name, "entityType": "test", "observations": list(observations)}


def relation(source, target):
    return {"type": "relation", "from": source, "to": target, "relationType": "links"}


def without_type(record):
    return {key: value for key, value in record.items() if key != "type"}


def write_store(records):
    """Seed the store while the server is idle; it re-reads the file on every call."""
    STORE.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")


def read_store():
    entities, relations, damaged = {}, set(), 0
    for line in STORE.read_text(encoding="utf-8").split("\n"):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            damaged += 1
            continue
        if record["type"] == "entity":
            entities[record["name"]] = set(record["observations"])
        else:
            relations.add((record["from"], record["to"]))
    return entities, relations, damaged


# Each scenario returns (seed records, [(tool, arguments, check(entities, relations))]).


def create_entities(n):
    return [], [
        ("create_entities", {"entities": [without_type(entity(f"new-{i}"))]}, lambda e, r, i=i: f"new-{i}" in e)
        for i in range(n)
    ]


def add_observations(n):
    return [entity("shared")], [
        (
            "add_observations",
            {"observations": [{"entityName": "shared", "contents": [f"fact-{i}"]}]},
            lambda e, r, i=i: f"fact-{i}" in e.get("shared", ()),
        )
        for i in range(n)
    ]


def create_relations(n):
    return [entity("hub")] + [entity(f"leaf-{i}") for i in range(n)], [
        (
            "create_relations",
            {"relations": [without_type(relation("hub", f"leaf-{i}"))]},
            lambda e, r, i=i: ("hub", f"leaf-{i}") in r,
        )
        for i in range(n)
    ]


def delete_entities(n):
    return [entity(f"old-{i}") for i in range(n)], [
        ("delete_entities", {"entityNames": [f"old-{i}"]}, lambda e, r, i=i: f"old-{i}" not in e) for i in range(n)
    ]


def delete_observations(n):
    return [entity("shared", [f"fact-{i}" for i in range(n)])], [
        (
            "delete_observations",
            {"deletions": [{"entityName": "shared", "observations": [f"fact-{i}"]}]},
            lambda e, r, i=i: "shared" in e and f"fact-{i}" not in e["shared"],
        )
        for i in range(n)
    ]


def delete_relations(n):
    seed = [entity("hub")] + [entity(f"leaf-{i}") for i in range(n)] + [relation("hub", f"leaf-{i}") for i in range(n)]
    return seed, [
        (
            "delete_relations",
            {"relations": [without_type(relation("hub", f"leaf-{i}"))]},
            lambda e, r, i=i: "hub" in e and ("hub", f"leaf-{i}") not in r,
        )
        for i in range(n)
    ]


def mixed(n):
    parts = [create_entities, add_observations, create_relations, delete_entities]
    seed, calls = [], []
    for part in parts:
        part_seed, part_calls = part(max(1, n // len(parts)))
        seed += part_seed
        calls.append(part_calls)
    return seed, [call for group in zip(*calls) for call in group]


SCENARIOS = [
    create_entities,
    add_observations,
    create_relations,
    delete_entities,
    delete_observations,
    delete_relations,
    mixed,
]


async def run(scenario, sessions, writes):
    seed, calls = scenario(writes)
    write_store(seed)
    results = await asyncio.gather(
        *(sessions[i % len(sessions)].call_tool(tool, args) for i, (tool, args, _) in enumerate(calls)),
        return_exceptions=True,
    )
    confirmed = [not isinstance(r, BaseException) and not getattr(r, "isError", getattr(r, "is_error", False)) for r in results]
    entities, relations, damaged = read_store()
    kept = sum(ok and check(entities, relations) for ok, (_, _, check) in zip(confirmed, calls))
    return {
        "scenario": scenario.__name__,
        "clients": len(sessions),
        "calls": len(calls),
        "confirmed": sum(confirmed),
        "failed": len(calls) - sum(confirmed),
        "kept": kept,
        "lost": sum(confirmed) - kept,
        "damaged": damaged,
    }


def wait_until_up(proxy, seconds=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if proxy.poll() is not None:
            sys.exit(f"mcp-proxy exited with {proxy.returncode} before it was ready")
        try:
            urllib.request.urlopen(f"{BASE}/status", timeout=2).read()
            return
        except OSError:
            time.sleep(0.5)
    sys.exit("mcp-proxy did not start in time")


async def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--writes", type=int, default=20, help="overlapping calls per scenario")
    parser.add_argument("--clients", type=int, nargs="+", default=[1, 4], help="client counts to test")
    parser.add_argument("--rounds", type=int, default=1)
    options = parser.parse_args()

    if STORE.exists():
        sys.exit(f"{STORE} already exists: refusing to run against a store this test did not create")
    STORE.parent.mkdir(parents=True, exist_ok=True)

    proxy = subprocess.Popen(
        ["mcp-proxy", "--pass-environment", "--host", "127.0.0.1", "--port", "7040", "--named-server-config", CONFIG],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=os.environ,
    )
    rows = []
    try:
        wait_until_up(proxy)
        print(f"{'scenario':<20} clients calls confirmed failed kept lost damaged-lines")
        for clients in options.clients:
            async with AsyncExitStack() as stack:
                sessions = []
                for _ in range(clients):
                    streams = await stack.enter_async_context(sse_client(f"{BASE}/servers/memory/sse"))
                    session = await stack.enter_async_context(ClientSession(*streams))
                    await session.initialize()
                    sessions.append(session)
                for _ in range(options.rounds):
                    for scenario in SCENARIOS:
                        row = await run(scenario, sessions, options.writes)
                        rows.append(row)
                        print(
                            f"{row['scenario']:<20} {row['clients']:>7} {row['calls']:>5} {row['confirmed']:>9} "
                            f"{row['failed']:>6} {row['kept']:>4} {row['lost']:>4} {row['damaged']:>13}",
                            flush=True,
                        )
    finally:
        proxy.terminate()
        proxy.wait(10)

    totals = {key: sum(row[key] for row in rows) for key in ("calls", "confirmed", "failed", "kept", "lost", "damaged")}
    leftovers = sorted(p.name for p in STORE.parent.iterdir() if p != STORE)
    print("TOTAL", json.dumps(totals), "leftover files:", leftovers)
    bad = totals["lost"] or totals["failed"] or totals["damaged"]
    print("FAIL" if bad else "PASS")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
