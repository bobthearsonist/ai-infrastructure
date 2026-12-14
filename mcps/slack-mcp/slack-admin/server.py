"""Channel and user administration for the agents' Slack workspace.

Fills gaps in slack-mcp-server, which runs beside this in the same container:
a live public channel directory, channel lifecycle (create, invite, purpose,
topic, archive) and a user listing. Stdio MCP server; mcp-proxy serves it.
"""

import os
from typing import Any, Iterator

from mcp.server.fastmcp import FastMCP
from slack_sdk import WebClient
from slack_sdk.http_retry.builtin_handlers import RateLimitErrorRetryHandler

PAGE_SIZE = 200

client = WebClient(token=os.environ["SLACK_MCP_XOXB_TOKEN"])
client.retry_handlers.append(RateLimitErrorRetryHandler(max_retry_count=3))

mcp = FastMCP("slack-admin")


def _paginate(method, key: str, **kwargs: Any) -> Iterator[dict]:
    cursor = None
    while True:
        response = method(limit=PAGE_SIZE, cursor=cursor, **kwargs)
        yield from response.get(key, [])
        cursor = (response.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            return


@mcp.tool()
def channels_directory(include_archived: bool = False) -> list[dict]:
    """List the workspace's public channels, read live from Slack.

    Returns id, name, topic, purpose, member count, whether the bot is a
    member, and whether the channel is archived.
    """
    return [
        {
            "id": c["id"],
            "name": c["name"],
            "topic": (c.get("topic") or {}).get("value", ""),
            "purpose": (c.get("purpose") or {}).get("value", ""),
            "members": c.get("num_members", 0),
            "is_member": c.get("is_member", False),
            "is_archived": c.get("is_archived", False),
        }
        for c in _paginate(
            client.conversations_list,
            "channels",
            types="public_channel",
            exclude_archived=not include_archived,
        )
    ]


@mcp.tool()
def channels_create(name: str, purpose: str = "", topic: str = "") -> dict:
    """Create a public channel, optionally setting its purpose and topic.

    Slack requires lowercase names of letters, digits, hyphens and underscores,
    at most 80 characters. The bot becomes a member of the new channel.
    """
    channel = client.conversations_create(name=name, is_private=False)["channel"]
    if purpose:
        client.conversations_setPurpose(channel=channel["id"], purpose=purpose)
    if topic:
        client.conversations_setTopic(channel=channel["id"], topic=topic)
    return {"id": channel["id"], "name": channel["name"]}


@mcp.tool()
def channels_invite(channel_id: str, user_ids: list[str]) -> dict:
    """Invite users (by user ID) to a channel the bot is a member of."""
    client.conversations_invite(channel=channel_id, users=",".join(user_ids))
    return {"id": channel_id, "invited": user_ids}


@mcp.tool()
def channels_set_purpose(channel_id: str, purpose: str) -> dict:
    """Set a channel's purpose (its description)."""
    client.conversations_setPurpose(channel=channel_id, purpose=purpose)
    return {"id": channel_id, "purpose": purpose}


@mcp.tool()
def channels_set_topic(channel_id: str, topic: str) -> dict:
    """Set a channel's topic (the line shown in the channel header)."""
    client.conversations_setTopic(channel=channel_id, topic=topic)
    return {"id": channel_id, "topic": topic}


@mcp.tool()
def channels_archive(channel_id: str) -> dict:
    """Archive a channel. A workspace admin can unarchive it in Slack."""
    client.conversations_archive(channel=channel_id)
    return {"id": channel_id, "archived": True}


@mcp.tool()
def users_list() -> list[dict]:
    """List the workspace's users that are not deactivated, bots included."""
    return [
        {
            "id": u["id"],
            "name": u.get("name", ""),
            "real_name": u.get("real_name") or (u.get("profile") or {}).get("real_name", ""),
            "is_bot": u.get("is_bot", False),
        }
        for u in _paginate(client.users_list, "members")
        if not u.get("deleted", False)
    ]


if __name__ == "__main__":
    mcp.run()
