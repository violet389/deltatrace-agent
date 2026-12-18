"""Create local evaluation credentials without printing them. Existing files are never replaced."""

import json
import os
import secrets
from pathlib import Path


def bootstrap(drill=False):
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
    if drill:
        for i in range(12):
            users[secrets.token_hex(32)] = {
                "tenant": "exercise",
                "user": f"load{i}",
                "role": "analyst",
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
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--drill", action="store_true", help="Add identities for an isolated test run"
    )
    bootstrap(parser.parse_args().drill)
