"""CI-only drills on a disposable Compose stack, never on a running customer deployment."""

import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from smoke import check

BASE = "http://127.0.0.1:8717"
TOTAL = 360
WORKERS = 6


def compose(*args):
    return subprocess.run(
        ["docker", "compose", *args],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
        timeout=90,
    ).stdout.strip()


def wait_ready(client):
    start = time.perf_counter()
    while time.perf_counter() - start < 35:
        try:
            if client.get("/ready").status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.25)
    raise RuntimeError("gateway not ready")


def identities():
    line = next(
        s
        for s in Path(".env").read_text(encoding="utf8").splitlines()
        if s.startswith("DELTA_USERS=")
    )
    users = json.loads(line.split("=", 1)[1].strip("'"))
    assert {i["tenant"] for i in users.values()} == {"sample", "exercise"}
    keys = [
        {"Authorization": "Bearer " + k}
        for k, v in users.items()
        if v["tenant"] == "exercise"
    ]
    assert len(keys) == 12
    return keys


def pressure(client, keys):
    cases = [("净销售额", -670900), ("耳机支付金额", -372200), ("直播间订单量", -26)]

    def run(i):
        question, expected = cases[i % len(cases)]
        begin = time.perf_counter()
        r = client.post(
            "/analyse", json={"question": question}, headers=keys[i % len(keys)]
        )
        ms = round((time.perf_counter() - begin) * 1000, 2)
        r.raise_for_status()
        answer = r.json()
        assert answer["status"] == "ok" and answer["total"]["delta"] == expected
        return ms

    start = time.perf_counter()
    with ThreadPoolExecutor(WORKERS) as pool:
        times = sorted(pool.map(run, range(TOTAL)))
    elapsed = time.perf_counter() - start
    return {
        "requests": len(times),
        "concurrency": WORKERS,
        "seconds": round(elapsed, 2),
        "p50_ms": times[len(times) // 2 - 1],
        "p95_ms": times[len(times) * 95 // 100 - 1],
        "max_ms": times[-1],
    }


def failover(client, headers):
    first = (
        client.post("/analyse", json={"question": "净销售额"}, headers=headers)
        .raise_for_status()
        .json()
    )
    assert first["version"] == 1
    begin = time.perf_counter()
    compose("stop", "-t", "8", "api")
    assert not compose("ps", "--status", "running", "-q", "api")
    wait_ready(client)
    q = {"question": "那只看耳机呢", "version": 1, "session": first["session"]}
    second = client.post("/analyse", json=q, headers=headers).raise_for_status().json()
    # A drill-down selected by the agent is not an explicit user filter.
    assert second["version"] == 2 and second["initial"] == {"category": "耳机"}
    assert second["total"]["delta"] == -425200
    assert second["revision"] == first["revision"]
    elapsed = time.perf_counter() - begin
    assert client.post("/analyse", json=q, headers=headers).status_code == 409
    third = (
        client.post(
            "/analyse",
            json={**q, "version": 2, "question": "那只看直播间呢"},
            headers=headers,
        )
        .raise_for_status()
        .json()
    )
    assert third["initial"] == {"channel": "直播间", "category": "耳机"}
    assert third["version"] == 3 and third["total"]["delta"] == -435000
    return round(elapsed, 2)


def recovery():
    # Dedicated CI container, no host backup files or credentials in the job output.
    def db(*args):
        return compose("exec", "-T", "db", *args)

    def signature(name):
        tables = {
            "dt_sessions": "owner_key,sid",
            "dt_events": "rid",
            "dt_versions": "tenant",
            "dt_sources": "tenant",
        }
        statements = [
            f"SELECT count(*),md5(string_agg(row_to_json(t)::text,',' ORDER BY {sort})) FROM {table} t"
            for table, sort in tables.items()
        ]
        return db(
            "psql",
            "-U",
            "postgres",
            "-d",
            name,
            "-v",
            "ON_ERROR_STOP=1",
            "-Atc",
            ";".join(statements),
        )

    before = signature("deltatrace")
    assert len(before.splitlines()) == 4 and all(
        int(s.split("|")[0]) > 0 for s in before.splitlines()
    )
    begin = time.perf_counter()
    db("pg_dump", "-U", "postgres", "-Fc", "-f", "/tmp/drill.dump", "deltatrace")
    db("createdb", "-U", "postgres", "dt_recovery")
    db(
        "pg_restore",
        "-U",
        "postgres",
        "--exit-on-error",
        "--single-transaction",
        "-d",
        "dt_recovery",
        "/tmp/drill.dump",
    )
    assert signature("dt_recovery") == before
    compose(
        "exec",
        "-T",
        "standby",
        "python",
        "-c",
        "import os; from sqlalchemy.engine import make_url; from storage import Store; from agent import analyse; "
        "s=Store(make_url(os.environ['DELTA_DB']).set(database='dt_recovery').render_as_string(hide_password=False)); "
        "assert analyse('净销售额',s.source('exercise'))['total']['delta']==-670900",
    )
    return round(time.perf_counter() - begin, 2)


def main():
    if (
        os.getenv("GITHUB_ACTIONS") != "true"
        or os.getenv("COMPOSE_PROJECT_NAME") != "dt_drill"
        or not __debug__
    ):
        raise SystemExit("disposable CI project only")
    keys = identities()
    compose(
        "exec",
        "-T",
        "api",
        "python",
        "-c",
        "from app import app;from ledger import sample;app.state.store.publish('exercise',sample())",
    )
    with httpx.Client(base_url=BASE, trust_env=False, timeout=15) as client:
        wait_ready(client)
        check()
        report = pressure(client, keys)
        report["stop_to_followup_s"] = failover(client, keys[0])
        check()
        report["dump_restore_check_s"] = recovery()
        compose("start", "api")
        wait_ready(client)
    line = json.dumps(report)
    print("DRILL_RESULT " + line)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf8") as f:
        f.write("### Synthetic HTTP, failover and restore drill\n\n" + line + "\n")


if __name__ == "__main__":
    main()
