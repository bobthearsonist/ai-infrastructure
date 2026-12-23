# syntax=docker/dockerfile:1
# Slack for agents: korotovsky/slack-mcp-server (messages, threads, reactions, user search)
# and the slack-admin companion (channel directory and lifecycle, user list), both stdio
# children of one mcp-proxy. Own container, like mcps/flair-mcp: the shared stdio-proxy
# would hand the bot token to every child (--pass-environment) and fails all servers when
# one fails.

# Same base image as mcps/paperless and mcps/flair-mcp. Python 3.13 on Alpine.
FROM ghcr.io/sparfenyuk/mcp-proxy:v0.15.0@sha256:ecbe838e41b3bbfaccc009b234d34bc285b8bf4479d143454e5a35cf41f646b2

# Release binary, verified by checksum. linux-arm64 only, because this stack runs on Apple
# Silicon. For amd64 use slack-mcp-server-linux-amd64,
# sha256:d1525962e9b9dbfdd2eaf48d0a81ca1eca7d8f1862b8d34931b812c850b3e568.
ADD --chmod=0555 \
    --checksum=sha256:a307a48d16c2261346bdc257274cdcdb8b2027c867dc971b41d52cef36472c88 \
    https://github.com/korotovsky/slack-mcp-server/releases/download/v1.3.0/slack-mcp-server-linux-arm64 \
    /opt/slack-mcp/slack-mcp-server

# The base is musl, so a binary that needs a dynamic loader (glibc) would fail at runtime
# with a misleading "not found". Fail the build instead if the ELF has a PT_INTERP header.
RUN python3 - /opt/slack-mcp/slack-mcp-server <<'EOF'
import struct, sys
b = open(sys.argv[1], "rb").read()
if b[:4] != b"\x7fELF" or b[4] != 2 or b[5] != 1:
    sys.exit("not a 64-bit little-endian ELF")
phoff, = struct.unpack_from("<Q", b, 0x20)
phentsize, phnum = struct.unpack_from("<HH", b, 0x36)
if any(struct.unpack_from("<I", b, phoff + i * phentsize)[0] == 3 for i in range(phnum)):
    sys.exit("slack-mcp-server is dynamically linked; it needs a static build")
EOF

# slack-admin gets its own venv, built from the system interpreter: the proxy's /app/.venv
# is first on PATH and must stay untouched. Wheels only, every one checked against the
# hashes in requirements.txt, so no build tooling or sdist code runs in this image.
WORKDIR /opt/slack-admin
COPY slack-admin/requirements.txt ./
RUN /usr/local/bin/python3 -m venv venv \
 && venv/bin/pip install --no-cache-dir --disable-pip-version-check \
      --require-hashes --only-binary :all: -r requirements.txt
COPY slack-admin/server.py ./

WORKDIR /opt/slack-mcp
COPY servers.json entrypoint.sh wake/wake.py ./
RUN chmod 0555 entrypoint.sh \
 && addgroup -S mcp && adduser -S -G mcp -H -s /sbin/nologin mcp

USER mcp
EXPOSE 7019
ENTRYPOINT ["/opt/slack-mcp/entrypoint.sh"]
