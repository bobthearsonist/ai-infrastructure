# shopping-mcp

Finds and prices products from several MCP servers behind one address. It never pays: a person
finishes every purchase.

| | |
|---|---|
| Container | `shopping-mcp` on its own network, published on `127.0.0.1:7022` only |
| mcpx URL | `http://host.docker.internal:7022/mcp`, streamable HTTP, stateless (server name `shopping`) |
| Tool group | `shopping` in `mcps/mcpx/app.yaml` |
| Image | `shopping-mcp:local`, built locally for `arm64` or `amd64`. Never push it to a public registry: it contains RockAuto's scraper, which has no license |

`server.py` joins the sources with [FastMCP](https://gofastmcp.com) proxies and prefixes each tool
with its source, such as `shop_search_catalog`. `sources.py` holds the sources and the tool list,
and `checkout.py` what a checkout may contain.
No source needs a key or a sign-in, and the container holds no secrets.

It stays off `ai-shared` because it reads untrusted text from stores; see "Security" in
[mcps/mcpx/readme.md](../mcpx/readme.md#security).

## Sources, tools and hosts

| Source | What it is | Tools | Hosts it contacts |
|---|---|---|---|
| `shop` | Shopify's Shop, remote | `search_catalog`, `lookup_catalog`, `get_product`, `ask_business`, `create_checkout`, `get_checkout`, `update_checkout` | `mcp.shop.com` |
| `shopsavvy` | [ShopSavvy](https://shopsavvy.com), remote | `product_lookup`, `product_search`, `product_offers`, `product_offers_retailer`, `product_price_history` | `api.shopsavvy.com` |
| `channel3` | [Channel3](https://trychannel3.com), remote | `search_products`, `get_products` | `mcp.trychannel3.com` |
| `nhtsa` | `@cyanheads/nhtsa-vehicle-safety-mcp-server`, in the container | `decode_vin`, `get_safety_ratings`, `get_vehicle_safety`, `lookup_vehicles`, `search_bulletins`, `search_complaints`, `search_investigations`, `search_recalls` | `api.nhtsa.gov`, `vpic.nhtsa.dot.gov`, `static.nhtsa.gov` |
| `guns` | `gunsnprices-mcp`, in the container | `cost_per_round`, `find_price_comparison_pages`, `identify_firearm_model`, `list_supported`, `lookup_caliber`, `parse_product_title` | none |
| `rockauto` | [rockauto-mcp](https://github.com/BrianLeishman/rockauto-mcp), an unofficial scraper, in the container | `browse_category`, `get_part_details`, `get_parts`, `list_categories`, `list_engines`, `list_makes`, `list_models`, `list_years`, `search_part_number`, `search_parts` | `www.rockauto.com` |

All of it is HTTPS on port 443. FastMCP's and the NHTSA server's usage reporting are turned off.

What to know about each:

- **shop** returns shipping options and their prices from `create_checkout`, given only a country,
  city, state and postal code. Tax and arrival dates may be missing. Its catalog tools send each
  store's page as HTML, once per variant, which made results too big for web apps. The server passes
  on short plain text and one image, and leaves out what a variant repeats from its product.
- **shopsavvy** works without a key, up to 10 calls a minute and 100 an hour.
- **nhtsa** downloads NHTSA's bulk files for broad recall searches and investigations, which is
  most of the container's memory growth.
- **guns** is an offline snapshot: it parses titles and links to price pages, and has no live prices.
- **rockauto** imitates a browser, so heavy use can get the public IP address blocked.
  `search_part_number` loads one or two pages; `search_parts` can load dozens. Part number results
  include cross-references and carry no price. `rockauto_fetch.mjs` turns HTTP errors into tool
  errors, because the scraper itself would report a blocked request as "no results".

## What it refuses

Clients may be allowed to call every gateway tool without asking, so a rule in a prompt is not
enough. The server enforces these itself:

- **Unlisted tools are hidden, and calls to them are refused.** That covers completing a checkout,
  spend requests and permissions, accounts, orders, carts, reviews and price watches, and any tool
  a source adds later. Resources and prompts are hidden too.
- **A source can't question the user.** A tool result that asks for input is refused, and so are
  calls that carry answers. Elicitation, sampling and roots requests get no relay, so sources are
  told the client doesn't support them. Of a source's protocol errors only the text goes on.
- **A checkout is held to an allowlist.** `shop_create_checkout` and `shop_update_checkout` take
  items and quantities, discount codes, shipping choices, currency, language, `reviewer: human`,
  and a country, region, city and short postal code. Each value must have the right form. Any other
  field with a value is refused; empty ones pass, because Shop asks clients to send them back.
  Creating a checkout charges nothing.
- **The other `shop_` tools refuse fields named for personal or payment details**, at any depth and
  inside values packed as JSON: names, addresses, email, phone, contacts, recipients, cards and the
  like. A country, region and city pass, and so does `name` in product attributes and options.
- **RockAuto's scraper reaches only `https://www.rockauto.com`.** Its tools refuse other URLs, and
  `rockauto_fetch.mjs` checks every request and redirect before it is sent, because the scraper
  also follows links it finds in pages.
- **Gateway request headers and `_meta` are not passed on**, so the API key, user and client
  details never reach a store.
- **Other Host and Origin headers are rejected**, which stops DNS rebinding from a web page.

**What can still get through.** The checks look at field names and the form of a value, not its
meaning, so personal details written into these reach the shop:

- search queries, questions to a shop, `context.intent` outside checkouts, and what any tool of
  another source takes
- a region or city, which in a checkout can be any words without digits, and elsewhere any text
- IDs, discount codes and idempotency keys, which can be any text without spaces
- outside checkouts, a field whose name gives nothing away, such as `note`

The server's instructions tell clients to keep personal details out, but nothing enforces it there.

## Run

```bash
docker compose up -d --build        # start or rebuild
```

Recreating the container needs no mcpx restart; the server is stateless.

`SOURCES` picks the sources, comma separated; empty means all. For example,
`SOURCES=shop,shopsavvy,channel3,nhtsa,guns` leaves out RockAuto.

Allow about 470 MiB with every source after real use, or 390 MiB without RockAuto. Idle is 210 to
270 MiB.

**Behind an egress proxy**, set `HTTPS_PROXY`, `NO_PROXY=127.0.0.1,localhost` and
`NODE_USE_ENV_PROXY=1`; Node ignores proxy settings without the last one. Every source then goes
through the proxy, and the hosts above are the allowlist it needs.

`SKILLS_DIR` names a directory of [skills](https://agentskills.io/specification) to serve beside
the tools, one folder each, through the MCP Skills extension. Mount it read-only. Unset, which is
the default, serves none. Skills are read at start, and an invalid one stops the server, as does any
dotfile or symlink, because every file in a skill folder is served. A gateway
must pass the extension: agentgateway does from 1.8, and mcpx doesn't.

With `SKILLS_DIR` set there is one more tool, `read_skill`, for apps that only call tools, such as
Muse. It returns one file of one skill as text and finds it by name among the files read at start, so
it can't return anything else. Its description lists the skills and when to use each. A gateway's
rules for skill resources don't cover it: it returns the files of every folder in `SKILLS_DIR`.

## Check it

The health check makes a real `tools/list` request, because a dead source only makes its own
tools disappear. It fails if a bundled source is missing. A missing remote source is only named: a
restart can't bring a shop back, and an outage there must not block a deploy.

All sources are asked at once and get 10 seconds to connect and list their tools, so one that hangs
is left out without holding up the rest. A bundled server that is still starting is left out too, but
goes on starting for up to 60 seconds. A tool call gets 55 seconds.

```bash
docker exec shopping-mcp python /opt/shopping/healthcheck.py
```

## Test

The tests run in the image without a network. The bundled servers are real; the remote ones are
fakes that also offer the tools that must stay hidden.

```bash
docker build --target test -t shopping-mcp:test .
docker run --rm --network none shopping-mcp:test
```

When you add a protection, take it out once and check that a test fails.

## Updates

Renovate opens pull requests for the pins in the `Dockerfile`, `node/` and `pyproject.toml`, except
new Node and Python versions, which move by hand. The bundled servers, RockAuto, FastMCP and majors
first wait for a tick on its dependency dashboard (rules in [renovate.json](../../renovate.json)).
Merging deploys nothing: run the tests, rebuild here, and deploy the edge's copy separately from
homelab-edge.

## Add a source or a tool

1. Add it to `SOURCES` in `sources.py`, naming each tool. Never list a tool that pays, approves
   spending, reads an account or orders, or posts anything public.
2. For a bundled server, pin it in `node/package.json` and refresh the lockfile with
   `npm install --package-lock-only --ignore-scripts` in `node/`. The Dockerfile fetches RockAuto by
   commit instead, because it has no license file and can't be copied into this repository.
3. Add the tools to `EXPECTED` in `tests/test_shopping.py`, and a remote source's other tools to
   `FORBIDDEN`. Run the tests.
4. Add its hosts to the table above, and to the allowlist of any egress proxy in front of it.
5. Name the tools in the `shopping` group in `mcps/mcpx/app.yaml`, then restart mcpx.

Two version traps: bundled servers run with FastMCP's `mode="legacy"`, because `gunsnprices-mcp`
loses its tools on the newest protocol; and the NHTSA server needs Node 24, since npm on Node 22
picks an old release without `search_bulletins`.
