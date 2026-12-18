import os
import secrets
from concurrent.futures import ThreadPoolExecutor

import fakeredis
import pytest
from fastapi.testclient import TestClient

from ledger import sample
from service import create
from storage import Conflict, Limits, Store


@pytest.fixture
def store(tmp_path):
    url = os.getenv("DELTA_TEST_DB", "sqlite:///" + (tmp_path / "state.db").as_posix())
    s = Store(url)
    yield s
    s.db.dispose()


def test_simultaneous_cas(store):
    sid = secrets.token_hex(16)
    store.save("alice", sid, 0, {"metric": "orders"})

    def save(_):
        try:
            return store.save("alice", sid, 1, {"metric": "net"})
        except Conflict:
            return -1

    with ThreadPoolExecutor(max_workers=5) as pool:
        assert sorted(pool.map(save, range(5))) == [-1, -1, -1, -1, 2]
    assert store.get("bob", sid) == (0, None)


def test_expiry(store):
    sid = secrets.token_hex(16)
    store.ttl = -1
    store.save("x", sid, 0, {"metric": "net"})
    assert store.get("x", sid) == (0, None)


def test_conversation(store):
    with TestClient(create(store=store)) as c:
        first = c.post(
            "/analyse", json={"question": "11月比10月净销售额下降了多少"}
        ).json()
        follow = {
            "question": "那只看耳机呢？",
            "session": first["session"],
            "version": 1,
        }
        second = c.post("/analyse", json=follow).json()
        assert second["initial"] == {"category": "耳机"} and second["metric"] == "net"
        assert second["version"] == 2 and second["periods"] == first["periods"]
        assert second["total"]["delta"] == -425200
        assert c.post("/analyse", json=follow).status_code == 409
        assert c.delete("/sessions/" + first["session"]).status_code == 200
        assert c.post("/analyse", json={**follow, "version": 2}).status_code == 409
        assert (
            c.post("/analyse", json={"question": "那只看耳机呢？"}).json()["status"]
            == "clarify"
        )


def test_private(store):
    keys = [secrets.token_hex(24) for _ in range(3)]
    accounts = {
        keys[0]: {"tenant": "west", "role": "viewer", "user": "a", "channel": "直播间"},
        keys[1]: {"tenant": "east", "role": "analyst", "user": "a"},
        keys[2]: {"tenant": "admin", "role": "admin", "user": "c"},
    }
    auth = [{"Authorization": "Bearer " + k} for k in keys]
    store.publish("west", sample())
    store.publish("east", sample(999, "single"))
    with TestClient(create(store=store, accounts=accounts, private=True)) as c:
        q = {"question": "净销售额"}
        assert c.post("/analyse", json=q).status_code == 401
        assert c.get("/metrics", headers=auth[1]).status_code == 403
        v = c.post("/analyse", json=q, headers=auth[0]).json()
        assert v["total"]["delta"] == -641700 and "evidence" not in v
        assert (
            c.post(
                "/analyse", json={"question": "平台店净销售额"}, headers=auth[0]
            ).status_code
            == 403
        )
        assert (
            c.post(
                "/analyse",
                json={**q, "session": v["session"], "version": 1},
                headers=auth[1],
            ).status_code
            == 409
        )
        assert c.post("/analyse", json=q, headers=auth[1]).json()["total"] != v["total"]
        assert (
            c.post("/analyse", json={**q, "model": True}, headers=auth[1]).status_code
            == 403
        )
        assert c.get("/metrics", headers=auth[2]).json()["window"] >= 4
        assert c.post("/analyse", json=q, headers=auth[2]).status_code == 503


def test_startup(store):
    with pytest.raises(ValueError):
        create(store=store, accounts={}, private=True)


def test_limit_redis(store):
    from redis import Redis

    cache = (
        Redis.from_url(os.environ["DELTA_TEST_REDIS"])
        if os.getenv("DELTA_TEST_REDIS")
        else fakeredis.FakeRedis()
    )
    limit = Limits(cache, quota=1)
    token = secrets.token_hex(32)
    accounts = {
        token: {"user": secrets.token_hex(8), "tenant": "tenant", "role": "viewer"}
    }
    headers = {"Authorization": "Bearer " + token}
    with TestClient(create(store, accounts, limit, True)) as c:
        store.publish("tenant", sample())
        assert (
            c.post(
                "/analyse", json={"question": "净销售额"}, headers=headers
            ).status_code
            == 200
        )
        assert (
            c.post(
                "/analyse", json={"question": "净销售额"}, headers=headers
            ).status_code
            == 429
        )


def test_sse(store):
    with TestClient(create(store=store)) as client:
        r = client.post("/stream", json={"question": "耳机净销售额"})
        assert r.text.index("event: step") < r.text.index("event: result")
        assert r.headers["content-type"].startswith("text/event-stream")
        assert (
            "event: error"
            in client.post("/stream", json={"question": "净销售额", "version": 7}).text
        )


def test_shape(store):
    with TestClient(create(store=store)) as c:
        for q in (
            {"sql": "SELECT 1", "question": "订单量"},
            {"question": "   "},
            {"question": "订单量", "tenant": "x"},
        ):
            assert c.post("/analyse", json=q).status_code == 422
