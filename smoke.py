"""Post-deployment tests for the local sample tenant, no production keys."""

import json
from pathlib import Path

import httpx


def check():
    raw = next(
        x
        for x in Path(".env").read_text(encoding="utf8").splitlines()
        if x.startswith("DELTA_USERS=")
    )
    users = json.loads(raw.split("=", 1)[1].strip("'"))
    with httpx.Client(
        base_url="http://127.0.0.1:8717", trust_env=False, timeout=8
    ) as client:
        assert client.get("/ready").json()["status"] == "ready"
        q = {"question": "净销售额"}
        assert client.post("/analyse", json=q).status_code == 401
        for token, identity in users.items():
            if identity["tenant"] == "exercise":
                continue
            assert identity["tenant"] == "sample"
            headers = {"Authorization": "Bearer " + token}
            report = (
                client.post("/analyse", json=q, headers=headers)
                .raise_for_status()
                .json()
            )
            limited = identity["role"] == "viewer"
            assert report["total"]["delta"] == (-3000 if limited else -2500)
            assert ("evidence" in report) != limited
            client.delete(
                "/sessions/" + report["session"], headers=headers
            ).raise_for_status()
    print("Sample authentication, channel scope, reconciliation and deletion OK")


if __name__ == "__main__":
    check()
