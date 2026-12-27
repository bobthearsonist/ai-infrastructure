"""Fails when the server is down or a bundled source's tools are missing.

A dead source doesn't fail the server: its tools just disappear from the list. So this makes a
real tools/list request and names each source that is incomplete. A remote source that is missing
is only named: a restart can't bring a shop back, and an outage there must not block a deploy.
"""

import json
import sys
import urllib.request

from sources import SOURCES, enabled, exposed

URL = "http://127.0.0.1:7022/mcp"


def missing(names: list[str], listed: set[str]) -> dict[str, list[str]]:
    return {name: gone for name in names if (gone := sorted(exposed([name]) - listed))}


def list_tools(url: str = URL, timeout: float = 25) -> set[str]:
    request = urllib.request.Request(
        url,
        data=b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}',
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    # No proxy: on the edge the environment names one, and this is a loopback request.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        return {tool["name"] for tool in json.load(response)["result"]["tools"]}


def main() -> None:
    try:
        gone = missing(enabled(), list_tools())
    except Exception as error:  # noqa: BLE001 - any failure means unhealthy
        sys.exit(f"tools/list failed: {error}")
    report = "; ".join(f"{name} is missing {', '.join(tools)}" for name, tools in gone.items())
    if any(SOURCES[name].script for name in gone):
        sys.exit(report)
    print(report or "ok")


if __name__ == "__main__":
    main()
