"""Make amazon-orders present itself as the browser its session came from.

Amazon rejects a copied session sent with a different User-Agent. neko-sync
records the source browser's in USER_AGENT_FILE; without that file the library's
own headers are used. Select with AMAZON_CONSTANTS_CLASS=amazon_neko.NekoConstants.
The file is read on every request, so a running server picks up a change.
"""

import os

from amazonorders.constants import Constants

USER_AGENT_FILE = os.path.expanduser("~/.config/amazonorders/user-agent")


# Set to try a User-Agent before it is saved.
override = ""


def _user_agent():
    if override:
        return override
    try:
        with open(USER_AGENT_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


class NekoConstants(Constants):
    def __getattribute__(self, name):
        value = super().__getattribute__(name)
        if name != "BASE_HEADERS":
            return value
        user_agent = _user_agent()
        if not user_agent:
            return value
        # The library's client hints describe its default browser, so drop them.
        kept = {k: v for k, v in value.items() if not k.startswith("Sec-Ch-")}
        return {**kept, "User-Agent": user_agent}
