"""Make amazon-orders present itself as the browser its session came from.

Amazon rejects a copied session sent with a different User-Agent. neko-sync
records the source browser's in USER_AGENT_FILE; without that file the library's
own headers are used. Select with AMAZON_CONSTANTS_CLASS=amazon_neko.NekoConstants.
The file is read at import, so a running server needs a restart to see a change.
"""

import os

from amazonorders.constants import Constants

USER_AGENT_FILE = os.path.expanduser("~/.config/amazonorders/user-agent")


def headers(user_agent):
    if not user_agent:
        return Constants.BASE_HEADERS
    # The library's client hints describe its default browser, so drop them.
    kept = {k: v for k, v in Constants.BASE_HEADERS.items() if not k.startswith("Sec-Ch-")}
    return {**kept, "User-Agent": user_agent}


def _saved_user_agent():
    try:
        with open(USER_AGENT_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


class NekoConstants(Constants):
    BASE_HEADERS = headers(_saved_user_agent())
