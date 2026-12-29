#!/usr/bin/env python3
"""Check the saved Amazon session, or replace it from browser cookies.

  import-session.py check    exit 0 if Amazon accepts the saved session, 3 if it is
                             signed out, 2 if that could not be determined
  import-session.py import   read {userAgent, cookies} (JSON) on stdin

An import is verified in a scratch jar first and only then moved into place, so
a signed-out browser can never overwrite a session that still works.
Cookie values are never printed.
"""

import json
import os
import sys
import tempfile

from amazonorders.conf import AmazonOrdersConfig
from amazonorders.session import AmazonSession

import amazon_neko


SIGNED_OUT = 3
UNKNOWN = 2


def check():
    try:
        session = AmazonSession(config=AmazonOrdersConfig())
        ok = session.auth_cookies_stored() and session.check_session(verify=True)
    except Exception as e:  # an outage or throttling says nothing about the session
        print(f"session: could not check ({type(e).__name__})")
        return UNKNOWN
    print(f"session: {'accepted' if ok else 'signed out'}")
    return 0 if ok else SIGNED_OUT


def import_cookies():
    jar = AmazonOrdersConfig().cookie_jar_path
    source = json.load(sys.stdin)
    os.makedirs(os.path.dirname(jar), mode=0o700, exist_ok=True)

    with tempfile.TemporaryDirectory(dir=os.path.dirname(jar)) as scratch:
        scratch_jar = os.path.join(scratch, os.path.basename(jar))
        config = AmazonOrdersConfig(data={
            "cookie_jar_path": scratch_jar,
            "constants_class": "amazon_neko.NekoConstants",
        })
        try:
            amazon_neko.override = source["userAgent"]
            AmazonSession(config=config).import_cookies(source["cookies"])
        except Exception as e:  # the message could quote a cookie, so print the type only
            print(f"import: rejected ({type(e).__name__}); saved session left unchanged")
            return 1
        # User-Agent first: if this is interrupted, the jar left behind is the dead one.
        scratch_agent = os.path.join(scratch, "user-agent")
        with open(scratch_agent, "w", encoding="utf-8") as f:
            f.write(source["userAgent"])
        os.replace(scratch_agent, amazon_neko.USER_AGENT_FILE)
        os.replace(scratch_jar, jar)

    print("import: Amazon accepted the session; saved")
    return 0


if __name__ == "__main__":
    commands = {"check": check, "import": import_cookies}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        sys.exit(__doc__)
    sys.exit(commands[sys.argv[1]]())
