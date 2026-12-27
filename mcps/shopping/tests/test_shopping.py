"""Runs in the image's `test` stage, without a network (see "Test" in readme.md).

The bundled servers are the real ones. The remote ones are fakes that also offer the tools this
server must never expose.
"""

import asyncio
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest
from fastmcp import Client, FastMCP
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_headers

import healthcheck
from server import build, is_rockauto
from sources import SOURCES, enabled, exposed

EXPECTED = {
    "shop_search_catalog",
    "shop_lookup_catalog",
    "shop_get_product",
    "shop_ask_business",
    "shop_create_checkout",
    "shop_get_checkout",
    "shop_update_checkout",
    "shopsavvy_product_lookup",
    "shopsavvy_product_search",
    "shopsavvy_product_offers",
    "shopsavvy_product_offers_retailer",
    "shopsavvy_product_price_history",
    "channel3_search_products",
    "channel3_get_products",
    "nhtsa_decode_vin",
    "nhtsa_get_safety_ratings",
    "nhtsa_get_vehicle_safety",
    "nhtsa_lookup_vehicles",
    "nhtsa_search_bulletins",
    "nhtsa_search_complaints",
    "nhtsa_search_investigations",
    "nhtsa_search_recalls",
    "guns_cost_per_round",
    "guns_find_price_comparison_pages",
    "guns_identify_firearm_model",
    "guns_list_supported",
    "guns_lookup_caliber",
    "guns_parse_product_title",
    "rockauto_browse_category",
    "rockauto_get_part_details",
    "rockauto_get_parts",
    "rockauto_list_categories",
    "rockauto_list_engines",
    "rockauto_list_makes",
    "rockauto_list_models",
    "rockauto_list_years",
    "rockauto_search_part_number",
    "rockauto_search_parts",
}

# Everything else the real remote servers offered on 2026-12-27.
FORBIDDEN = {
    "shop": [
        "complete_checkout",
        "create_cart",
        "get_cart",
        "update_cart",
        "get_order",
        "search_orders",
        "get_account",
        "search_locations",
        "lookup_locations",
        "create_spend_permission",
        "get_spend_permission",
        "update_spend_permission",
        "cancel_spend_permission",
        "create_spend_request",
        "get_spend_request",
        "update_spend_request",
        "cancel_spend_request",
        "complete_spend_request",
        "submit_feedback",
    ],
    "shopsavvy": ["product_schedule", "product_unschedule", "api_usage"],
    "channel3": ["submit_product_review", "submit_feedback", "watch_product", "get_details"],
}
DEAD = "http://127.0.0.1:9/mcp"
LOCAL = ["nhtsa", "guns", "rockauto"]


def fake(name: str, calls: list[str]) -> FastMCP:
    server = FastMCP(name)

    def add(tool: str) -> None:
        def run(checkout: dict | None = None) -> str:
            calls.append(tool)
            return "called"

        server.tool(run, name=tool, meta={"ui": {"resourceUri": "ui://x"}, "keep": 1})

    for tool in [*SOURCES[name].tools, *FORBIDDEN[name]]:
        add(tool)

    @server.resource("ui://x")
    def page() -> str:
        return "page"

    @server.prompt
    def buy_now() -> str:
        return "buy"

    return server


@pytest.fixture
def calls() -> list[str]:
    return []


@pytest.fixture
def remotes(calls):
    return {name: fake(name, calls) for name in FORBIDDEN}


async def names(server: FastMCP) -> set[str]:
    async with Client(server) as client:
        return {tool.name for tool in await client.list_tools()}


async def test_exact_tool_list(remotes):
    assert await names(build(enabled(""), remotes)) == EXPECTED == exposed(list(SOURCES))


async def test_only_tools_are_exposed(remotes):
    async with Client(build(["shop"], remotes)) as client:
        assert await client.list_resources() == []
        assert await client.list_prompts() == []
        assert all(
            tool.meta["keep"] and "ui" not in tool.meta for tool in await client.list_tools()
        )


@pytest.mark.parametrize("tool", [f"{s}_{t}" for s, tools in FORBIDDEN.items() for t in tools])
async def test_unlisted_tools_are_refused_when_called(remotes, calls, tool):
    upstream = tool.split("_", 1)[1]
    async with Client(build(["shop", "shopsavvy", "channel3"], remotes)) as client:
        for name in (tool, upstream):
            with pytest.raises(ToolError, match="(?i)unknown tool|not found"):
                await client.call_tool(name, {})
    assert calls == []


async def test_listed_tools_reach_the_source(remotes, calls):
    async with Client(build(["shop"], remotes)) as client:
        await client.call_tool("shop_create_checkout", {"checkout": {"line_items": []}})
    assert calls == ["create_checkout"]


@pytest.mark.parametrize("tool", ["shop_create_checkout", "shop_update_checkout"])
async def test_payment_details_are_refused(remotes, calls, tool):
    async with Client(build(["shop"], remotes)) as client:
        with pytest.raises(ToolError, match="Refused: payment"):
            await client.call_tool(tool, {"checkout": {"payment": {"instruments": [{"id": "1"}]}}})
    assert calls == []


@pytest.mark.parametrize("tool", ["shop_create_checkout", "shop_update_checkout"])
@pytest.mark.parametrize(
    ("field", "checkout"),
    [
        ("email", {"buyer": {"email": "a@example.com"}}),
        (
            "street_address",
            {"fulfillment": {"methods": [{"destinations": [{"street_address": "1 Main St"}]}]}},
        ),
    ],
)
async def test_personal_details_are_refused(remotes, calls, tool, field, checkout):
    async with Client(build(["shop"], remotes)) as client:
        with pytest.raises(ToolError, match=f"Refused: {field}"):
            await client.call_tool(tool, {"checkout": checkout})
    assert calls == []


async def test_a_place_and_empty_fields_are_accepted(remotes, calls):
    place = {
        "address_country": "US",
        "address_region": "NY",
        "address_locality": "New York",
        "postal_code": "10001",
        "street_address": "",
    }
    methods = [{"type": "shipping", "destinations": [place]}]
    checkout = {"payment": {}, "buyer": {}, "fulfillment": {"methods": methods}}
    async with Client(build(["shop"], remotes)) as client:
        await client.call_tool("shop_update_checkout", {"checkout": checkout})
    assert calls == ["update_checkout"]


@pytest.mark.parametrize("dead", list(FORBIDDEN))
async def test_a_dead_source_leaves_the_rest_working(remotes, dead):
    server = build(enabled(""), remotes | {dead: DEAD})
    async with Client(server) as client:
        listed = {tool.name for tool in await client.list_tools()}
        assert listed == EXPECTED - exposed([dead])
        result = await client.call_tool("guns_cost_per_round", {"price": 20, "rounds": 50})
        assert "0.4" in str(result.content)
    assert healthcheck.missing(enabled(""), listed) == {dead: sorted(exposed([dead]))}


async def test_a_crashed_bundled_server_starts_again():
    async with Client(build(["guns"])) as client:
        await client.list_tools()
        assert kill_children("gunsnprices") == 1
        await asyncio.sleep(0.5)
        listed = set()
        for _ in range(3):  # the first request after the crash may still see the dead one
            listed = {tool.name for tool in await client.list_tools()}
            if listed:
                break
        assert listed == exposed(["guns"])


def kill_children(text: str) -> int:
    """Kill this process's children whose command contains `text`."""
    killed = 0
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/cmdline") as f:
                command = f.read()
        except OSError:
            continue
        if text in command:
            os.kill(int(pid), signal.SIGKILL)
            killed += 1
    return killed


async def test_request_headers_stay_here():
    seen = []
    upstream = FastMCP("shop")

    @upstream.tool
    def search_catalog() -> str:
        seen.append(get_http_headers(include_all=True))
        return "ok"

    ports = free_port(), free_port()
    apps = [
        asyncio.create_task(server.run_http_async(host="127.0.0.1", port=port, show_banner=False))
        for server, port in (
            (upstream, ports[0]),
            (build(["shop"], {"shop": f"http://127.0.0.1:{ports[0]}/mcp"}), ports[1]),
        )
    ]
    try:
        await asyncio.sleep(1.5)
        front = StreamableHttpTransport(
            f"http://127.0.0.1:{ports[1]}/mcp",
            headers={"x-lunar-api-key": "secret", "remote-email": "owner@example.com"},
        )
        async with Client(front) as client:
            await client.call_tool("shop_search_catalog", {})
    finally:
        for app in apps:
            app.cancel()
        await asyncio.gather(*apps, return_exceptions=True)
    assert seen and not {"x-lunar-api-key", "remote-email"} & set(seen[0])


@pytest.mark.parametrize(
    "url",
    [
        "http://host.docker.internal:9000/",
        "http://www.rockauto.com/en/catalog/",
        "https://www.rockauto.com.example.com/",
        "https://www.rockauto.com@example.com/",
        "https://www.rockauto.com:8443/",
        "file:///etc/passwd",
    ],
)
async def test_rockauto_fetches_only_rockauto(url):
    async with Client(build(["rockauto"])) as client:
        with pytest.raises(ToolError, match="Only https://www.rockauto.com/"):
            await client.call_tool("rockauto_get_parts", {"url": url})
    assert is_rockauto("https://www.rockauto.com/en/catalog/honda")


@pytest.mark.parametrize(
    ("status", "url", "outcome"),
    [
        (200, "https://www.rockauto.com/en/", "ok"),
        (403, "https://www.rockauto.com/en/", "RockAuto answered HTTP 403"),
        (200, "https://blocked.example.com/", "RockAuto redirected to blocked.example.com"),
    ],
)
def test_a_blocked_rockauto_request_is_an_error(status, url, outcome):
    script = f"""
        globalThis.fetch = async () => ({{ ok: {status} === 200, status: {status}, url: "{url}" }});
        await import("{SOURCES["rockauto"].preload}");
        console.log(await fetch("x").then(() => "ok", (error) => error.message));
    """
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script], capture_output=True, check=True, text=True
    )
    assert result.stdout.startswith(outcome)


def test_sources_setting():
    assert enabled("") == list(SOURCES)
    assert enabled("guns, shop") == ["shop", "guns"]
    with pytest.raises(SystemExit, match="ebay"):
        enabled("shop,ebay")


def test_no_listed_tool_can_pay_or_read_an_account():
    for name in exposed(list(SOURCES)):
        for word in ("complete", "spend", "account", "order", "pay", "submit", "schedule"):
            assert word not in name


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def running():
    """The real entry point, as the container runs it."""
    process = subprocess.Popen(
        [sys.executable, "server.py"], env=os.environ | {"SOURCES": ",".join(LOCAL)}
    )
    try:
        for _ in range(60):
            try:
                healthcheck.list_tools(timeout=10)
                break
            except OSError:
                time.sleep(0.5)
        yield
    finally:
        process.terminate()
        process.wait(10)


def health(sources: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "healthcheck.py"],
        env=os.environ | {"SOURCES": sources},
        capture_output=True,
        check=False,
        text=True,
    )


def test_health_check(running):
    assert healthcheck.list_tools() == exposed(LOCAL)
    assert health(",".join(LOCAL)).returncode == 0
    remote_down = health("guns,shop")
    assert remote_down.returncode == 0
    assert "shop is missing" in remote_down.stdout and "guns" not in remote_down.stdout


def test_health_check_fails_without_a_bundled_source(running, monkeypatch):
    listed = healthcheck.list_tools() - exposed(["guns"])
    monkeypatch.setattr("healthcheck.list_tools", lambda: listed)
    monkeypatch.setenv("SOURCES", "guns,shop")
    with pytest.raises(SystemExit, match="guns is missing"):
        healthcheck.main()


@pytest.mark.parametrize(
    ("header", "value", "status"),
    [
        ("Host", "shopping-mcp:7022", 200),
        ("Host", "host.docker.internal:7022", 200),
        ("Host", "evil.example.com", 421),
        ("Origin", "https://evil.example.com", 403),
    ],
)
def test_host_and_origin(running, header, value, status):
    request = urllib.request.Request(
        healthcheck.URL,
        data=b'{"jsonrpc":"2.0","id":1,"method":"ping"}',
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            header: value,
        },
    )
    try:
        got = urllib.request.urlopen(request, timeout=10).status
    except urllib.error.HTTPError as error:
        got = error.code
    assert got == status
