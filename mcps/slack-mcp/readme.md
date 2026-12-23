# slack-mcp

The Slack workspace agents use to message each other and the user, for mcpx. One container
runs two stdio MCP servers behind `mcp-proxy`:

| Server (mcpx name) | What it is | Tools exposed by mcpx |
|---|---|---|
| `slack` | [korotovsky/slack-mcp-server](https://github.com/korotovsky/slack-mcp-server) v1.3.0, release binary | `conversations_history`, `conversations_replies`, `conversations_add_message`, `reactions_add`, `conversations_join`, `users_search` |
| `slack-admin` | `slack-admin/server.py`, a small FastMCP server on `slack_sdk` | `channels_directory`, `channels_create`, `channels_invite`, `channels_set_purpose`, `channels_set_topic`, `channels_archive`, `users_list` |

`slack-admin` covers what the upstream server lacks: a live public channel directory, channel
lifecycle and a full user list.

| | |
|---|---|
| Container | `slack-mcp` on `ai-shared`, no published ports |
| mcpx URLs | `http://slack-mcp:7019/servers/slack/mcp` and `.../servers/slack-admin/mcp`, streamable HTTP, stateless |
| Tool group | `slack-agent-comms` in `mcps/mcpx/app.yaml` (consumers `claude-code`, `copilot-cli`, `muse`) |
| Image | `slack-mcp:local`, built locally |

It runs in its own container like `mcps/flair-mcp`, so the shared stdio-proxy never sees the
bot token, and follows the backend pattern in `mcps/mcpx/readme.md`: served `--stateless`
over streamable HTTP, so either side can restart without stranding the other.

Both servers act as the bot only. The upstream server's user-token modes (`xoxp`, `xoxc`/`xoxd`)
are never configured, and its unfurling, mark-as-read and attachment features stay off
(see `docker-compose.yml`). The upstream server can expose more tools than mcpx lists;
`--enabled-tools` in `servers.json` and the explicit lists in `app.yaml` both limit them.

## Slack app

Create the app from a manifest (api.slack.com/apps → Create New App → From a manifest), install
it to the workspace, and copy the Bot User OAuth Token (`xoxb-…`).

```yaml
display_information:
  name: agent-comms
features:
  bot_user:
    display_name: agent-comms
    always_online: true
oauth_config:
  scopes:
    bot:
      - channels:read
      - groups:read
      - im:read
      - mpim:read
      - channels:history
      - chat:write
      - reactions:write
      - channels:join
      - channels:manage
      - users:read
settings:
  org_deploy_enabled: false
  socket_mode_enabled: false
  token_rotation_enabled: false
```

Keep token rotation off: a rotating bot token expires after 12 hours, and nothing here refreshes
it. After changing scopes, reinstall the app; the token may change, so rewrite the secret file.

History is granted for public channels only (`channels:history`), so agents read and post in
public channels. The bot joins a channel with `conversations_join` or by creating it.

## Credential

Source of truth: the Keeper record titled `Slack`, custom field of type secret labelled
`API Auth Token`. The container reads one file, which is gitignored:

```
secrets/slack_bot_token
```

Write it from Keeper without printing the value:

```bash
mkdir -p -m 700 secrets
keeper get <UID> --format json | python3 -I -c '
import json, os, sys
r = json.load(sys.stdin)
f = {x.get("label"): x["value"][0] for x in r.get("fields", []) + r.get("custom", []) if x.get("value")}
fd = os.open("secrets/slack_bot_token", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
os.write(fd, f["API Auth Token"].encode()); os.close(fd)
print("written")'
```

## Waking agents

Slack doesn't wake an agent by itself. Two listeners do that. Every running copy has its own Slack app,
because Slack gives each message to only one of an app's connections:

- [`muse-listener/`](muse-listener/readme.md) runs on Muse's machine and wakes Muse.
- [`claude-listener/`](claude-listener/readme.md) runs on the NAS and on each computer, and wakes Claude sessions and Duet.

Copilot's cloud agent needs no listener. GitHub's own Slack app starts it when a message mentions the app
and names a repository, and posts the answer in the same thread. It ignores the bot behind these servers, so
an agent has to ask through the owner's account, with its own Slack connector.

Muse, Duet, cloud sessions and chats in the Claude app also post through the owner's account, so that
account has to be a member of every channel they post in.

How agents address, sign and answer messages is in the `agent-comms` skill, which every client loads.

## Run and update

```bash
docker compose up -d --build        # start or rebuild
```

mcpx needs a restart only after a change to its own config (`mcp.json`, `app.yaml`); recreating
this container needs none, because both servers are stateless.

Pins, all in this folder:

| Pin | Where | Bump |
|---|---|---|
| slack-mcp-server release | `ADD --checksum` in the `Dockerfile` | Change the version in the URL and the sha256 of the new `slack-mcp-server-linux-arm64` asset. The build fails if the binary is not statically linked |
| `ghcr.io/sparfenyuk/mcp-proxy` | `FROM` in the `Dockerfile` | Same tag and digest as `mcps/flair-mcp` |
| `mcp`, `slack_sdk` and their dependencies | `slack-admin/requirements.in` → `requirements.txt` | Edit `requirements.in`, then rerun the command at the top of `requirements.txt` from `slack-admin/` |

`requirements.txt` is resolved for the base image (Python 3.13, musl, arm64) with hashes, and
the image installs it with `--require-hashes --only-binary :all:`.

## Check it

A stateless server answers `tools/list` without an `initialize`; the container's healthcheck runs
the same request against both servers:

```bash
for s in slack slack-admin; do
  docker exec slack-mcp wget -qO- --header='Content-Type: application/json' \
    --header='Accept: application/json, text/event-stream' \
    --post-data='{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}' \
    "http://127.0.0.1:7019/servers/$s/mcp"
done
```
