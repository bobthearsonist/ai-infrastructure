"""The sources and the fixed tool list.

A tool is exposed only if it is named here. Tools a source adds later stay hidden, and calls
to them are refused, until someone lists them. Never list a tool that pays, approves spending,
reads an account or orders, or posts anything public. The one tool from elsewhere is read_skill,
which server.py adds when it serves skills.

Standard library only: the health check imports this file every time it runs.
"""

import os
from dataclasses import dataclass, field

APP = "/opt/shopping"


@dataclass(frozen=True)
class Source:
    # Upstream tool name -> the name after the "<source>_" prefix.
    tools: dict[str, str]
    # Remote source: its MCP address.
    url: str | None = None
    # Bundled source: the script Node runs, and its settings.
    script: str | None = None
    preload: str | None = None  # a module Node loads first
    env: dict[str, str] = field(default_factory=dict)


def same(*names: str) -> dict[str, str]:
    return {name: name for name in names}


SOURCES: dict[str, Source] = {
    # Not listed, on purpose: complete_checkout, everything about spend requests, spend
    # permissions, accounts and orders, and the cart tools (a checkout is enough for a price).
    "shop": Source(
        url="https://mcp.shop.com/",
        tools=same(
            "search_catalog",
            "lookup_catalog",
            "get_product",
            "ask_business",
            "create_checkout",
            "get_checkout",
            "update_checkout",
        ),
    ),
    # Anonymous use: 10 calls a minute, 100 an hour. The schedule and usage tools need a key.
    "shopsavvy": Source(
        url="https://api.shopsavvy.com/mcp",
        tools=same(
            "product_lookup",
            "product_search",
            "product_offers",
            "product_offers_retailer",
            "product_price_history",
        ),
    ),
    # Not listed: tools marked for its own storefront UI only, public reviews, watches.
    "channel3": Source(
        url="https://mcp.trychannel3.com/",
        tools=same("search_products", "get_products"),
    ),
    "nhtsa": Source(
        script=f"{APP}/node/node_modules/@cyanheads/nhtsa-vehicle-safety-mcp-server/dist/index.js",
        env={
            "MCP_TRANSPORT_TYPE": "stdio",
            "MCP_LOG_LEVEL": "warning",
            "MCP_USAGE_REPORTING": "false",
            "OTEL_ENABLED": "false",
            "DO_NOT_TRACK": "1",
        },
        # Upstream names already start with nhtsa_; drop it so the prefix isn't doubled.
        tools={
            f"nhtsa_{name}": name
            for name in (
                "decode_vin",
                "get_safety_ratings",
                "get_vehicle_safety",
                "lookup_vehicles",
                "search_bulletins",
                "search_complaints",
                "search_investigations",
                "search_recalls",
            )
        },
    ),
    "guns": Source(
        script=f"{APP}/node/node_modules/gunsnprices-mcp/src/index.js",
        tools=same(
            "cost_per_round",
            "find_price_comparison_pages",
            "identify_firearm_model",
            "list_supported",
            "lookup_caliber",
            "parse_product_title",
        ),
    ),
    # Unofficial scraper. Mac only: leave it out of SOURCES on the edge.
    "rockauto": Source(
        script=f"{APP}/rockauto/build/index.js",
        preload=f"{APP}/rockauto_fetch.mjs",
        tools=same(
            "browse_category",
            "get_part_details",
            "get_parts",
            "list_categories",
            "list_engines",
            "list_makes",
            "list_models",
            "list_years",
            "search_part_number",
            "search_parts",
        ),
    ),
}


def enabled(value: str | None = None) -> list[str]:
    """The source names in SOURCES (comma separated), or every source when it is unset."""
    if value is None:
        value = os.environ.get("SOURCES", "")
    names = [name.strip() for name in value.split(",") if name.strip()]
    unknown = sorted(set(names) - SOURCES.keys())
    if unknown:
        raise SystemExit(f"SOURCES names unknown sources {unknown}; known: {sorted(SOURCES)}")
    return [name for name in SOURCES if name in names] if names else list(SOURCES)


def exposed(names: list[str]) -> set[str]:
    """Every tool name clients see for these sources."""
    return {f"{name}_{tool}" for name in names for tool in SOURCES[name].tools.values()}
