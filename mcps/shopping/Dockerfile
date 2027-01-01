# Shopping tools from several MCP servers behind one address. See readme.md.
#
# Every base is pinned by digest (multi-arch indexes, so arm64 and amd64 both build), every
# package by a lockfile with hashes, and package install scripts never run.

# --- node-build: the bundled Node servers -------------------------------------------------
# NHTSA 0.13.0 needs Node 24. On Node 22, npm silently installs 0.7.1, which has no service
# bulletin search; engine-strict in node/.npmrc turns that into an error.
FROM node:24-trixie-slim@sha256:fc3d17e5f2086c620cceb5410af6a7b1e44e6e3079865fbd991101784c896fe6 AS node-build
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates git \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/shopping/node
COPY node/package.json node/package-lock.json node/.npmrc ./
RUN npm ci --omit=dev --ignore-scripts --no-audit --no-fund

# RockAuto is an unofficial scraper without a license file, so its source is fetched here and
# never copied into this public repository. For the same reason, never push the built image to a
# public registry. Renovate (renovate.json) watches the branch named below; keep packageName
# pointing at the repository fetched here.
# renovate: packageName=https://github.com/BrianLeishman/rockauto-mcp branch=master
ARG ROCKAUTO_MCP_COMMIT=f41c2bf97a527d567beba6545e71ecaf7f935414
WORKDIR /opt/shopping/rockauto
RUN git init -q . \
 && git remote add origin https://github.com/BrianLeishman/rockauto-mcp.git \
 && git fetch -q --depth 1 origin "$ROCKAUTO_MCP_COMMIT" \
 && git checkout -q FETCH_HEAD \
 && rm -rf .git
# `agents` serves only its Cloudflare Worker, which isn't used here.
RUN npm ci --ignore-scripts --no-audit --no-fund \
 && npm exec --no -- tsc \
 && npm uninstall --omit=dev --ignore-scripts --no-audit --no-fund agents

# --- python-build: the server that joins them ---------------------------------------------
FROM ghcr.io/astral-sh/uv:python3.13-trixie-slim@sha256:c6596cb2d83b5631eadfed47fc0e764ff04410627982464a773739d93a8a23a6 AS python-build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /opt/shopping
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-build

FROM python-build AS python-test
RUN uv sync --frozen --no-build

# --- runtime ------------------------------------------------------------------------------
FROM python:3.13-slim-trixie@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f AS runtime
COPY --from=node-build /usr/local/bin/node /usr/local/bin/node
WORKDIR /opt/shopping
COPY --from=node-build /opt/shopping/node/node_modules ./node/node_modules
COPY --from=node-build /opt/shopping/rockauto/package.json ./rockauto/package.json
COPY --from=node-build /opt/shopping/rockauto/node_modules ./rockauto/node_modules
COPY --from=node-build /opt/shopping/rockauto/build ./rockauto/build
COPY --from=python-build /opt/shopping/.venv ./.venv
COPY sources.py server.py checkout.py healthcheck.py rockauto_fetch.mjs ./
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin mcp

ENV PATH=/opt/shopping/.venv/bin:/usr/local/bin:/usr/bin:/bin \
    HOME=/tmp \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FASTMCP_CHECK_FOR_UPDATES=off \
    FASTMCP_SHOW_SERVER_BANNER=false \
    FASTMCP_TELEMETRY_MODE=off
USER mcp
EXPOSE 7022
HEALTHCHECK --interval=2m --timeout=30s --retries=3 --start-period=60s --start-interval=5s \
  CMD ["python", "/opt/shopping/healthcheck.py"]
CMD ["python", "/opt/shopping/server.py"]

# --- test: `docker build --target test -t shopping-mcp:test .`, then run without a network -
FROM runtime AS test
COPY --from=python-test /opt/shopping/.venv ./.venv
COPY pyproject.toml ./
COPY tests ./tests
CMD ["python", "-m", "pytest", "-p", "no:cacheprovider", "-v"]

# The default target, so a plain `docker build .` gives the runtime image.
FROM runtime
