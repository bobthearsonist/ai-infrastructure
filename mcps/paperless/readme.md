# paperless

Read access to a Paperless-ngx archive for mcpx, using
[@baruchiro/paperless-mcp](https://github.com/baruchiro/paperless-mcp) behind `mcp-proxy`.

| | |
|---|---|
| Container | `paperless-mcp` on `ai-shared`, no published ports |
| mcpx URL | `http://paperless-mcp:7015/servers/paperless/sse` (server name `paperless`) |
| Tool group | `paperless-read` in `mcps/mcpx/app.yaml`: decides which tools clients see |
| Image | built locally from the `Dockerfile` and `package-lock.json`; Watchtower is off |

The read-only limit is the tool group's, not the server's: give the API token to a Paperless user that
can only read.

## Setup

Both files are gitignored.

1. `.env` beside the compose file: `PAPERLESS_URL`, the base URL of the instance. Compose refuses to
   start without it.
2. `secrets/paperless_api_key`: the API token alone. The entrypoint exits if it is missing or empty.
3. `docker compose up -d --build`

After rotating the token, replace the file and run `docker compose up -d --force-recreate`.

## Check

`docker ps` shows `paperless-mcp` as healthy. That proves the proxy is up, not that the token works: call
`list_tags` through a client for that.
