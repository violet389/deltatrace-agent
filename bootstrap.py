"""Create local evaluation credentials without printing them. Existing files are never replaced."""

import json
import os
import secrets
from pathlib import Path


def bootstrap():
    users = {
        secrets.token_hex(32): {
            "tenant": "sample",
            "user": "reviewer",
            "role": "analyst",
        },
        secrets.token_hex(32): {
            "tenant": "sample",
            "user": "limited",
            "role": "viewer",
            "channel": "直播间",
        },
    }
    with open(
        os.open(Path(".env"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
        "w",
        encoding="utf8",
    ) as f:
        print("DT_ADMIN_PASS=" + secrets.token_hex(32), file=f)
        print("DT_DB_PASS=" + secrets.token_hex(32), file=f)
        print("DELTA_USERS='" + json.dumps(users, ensure_ascii=False) + "'", file=f)
    print("Created .env locally. Never publish this file.")


if __name__ == "__main__":
    bootstrap()
