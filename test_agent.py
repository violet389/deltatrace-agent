import json
import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

import agent
from agent import analyse
from app import QUESTIONS, app
from evaluate import compare, oracle
from ledger import Ledger, compile_query, database, observe, sample
from planner import Plan, request_tool


def test_complete_trace():
    r = analyse(QUESTIONS[0])
    assert r["total"]["delta"] == -670900
    assert [s["rows"][0]["key"] for s in r["steps"]] == ["直播间", "耳机"]
    assert r["detail"] == {"gross": -421000, "refund": 14000}
    assert len(r["trace"]) <= 8
    assert compare(sample())["reversed"]


@pytest.mark.parametrize("scenario", ["none", "single", "split"])
@pytest.mark.parametrize("seed", [21, 47, 91])
def test_new_orders(seed, scenario):
    r = compare(sample(seed, scenario))
    assert r["agent_ok"]
    assert r["direct_ok"] == (scenario != "split")


@pytest.mark.parametrize(
    "question",
    [
        "销售额",
        "净销售额和订单量",
        "利润",
        "2022年净销售额",
        "净销售额华北",
        "净销售额不含直播间",
        "净销售额; DELETE FROM orders",
        "上周订单量",
        "平台店自营站净销售额",
    ],
)
def test_unclear(question):
    assert analyse(question)["status"] == "clarify"


def test_readonly():
    with database(sample()) as db, pytest.raises(sqlite3.OperationalError):
        db.execute("DELETE FROM orders")


@pytest.mark.parametrize(
    "dim,filters",
    [("unknown", {}), ("category", {"other": "耳机"}), (None, {"channel": "未知"})],
)
def test_allowlist(dim, filters):
    with pytest.raises(ValueError):
        compile_query("gross", dim, filters, False)


def test_params():
    sql, params = compile_query("net", "category", {"channel": "自营站"}, True)
    assert "自营站" not in sql and "自营站" in params


def test_missing_period():
    partial = Ledger([(1, "2026-10", "直播间", "耳机", 1000)], [])
    assert analyse("订单量", partial)["status"] == "empty"


def test_mixed_period_groups():
    data = Ledger(
        [(1, "2026-10", "直播间", "耳机", 1000), (2, "2026-11", "平台店", "键盘", 900)],
        [],
    )
    out = analyse("净销售额按品类", data)
    assert out["steps"][0]["rows"][0]["delta"] == -1000
    assert out["total"]["delta"] == -100


def test_flat():
    data = Ledger(
        [
            (1, "2026-10", "直播间", "耳机", 1000),
            (2, "2026-11", "平台店", "键盘", 1000),
        ],
        [],
    )
    r = analyse("净销售额", data)
    assert r["steps"] == [] and "持平" in r["summary"]


def test_retry_then_stop(monkeypatch):
    monkeypatch.setattr(agent, "control_totals", lambda *args: [0, 0])
    r = analyse("净销售额", sample(3, "none"))
    assert r["status"] == "blocked" and "total" not in r
    assert sum(t["name"] == "独立对账" for t in r["trace"]) == 2


def test_corrected_after_control(monkeypatch):
    original = agent.observe

    def wrong(*a, **k):
        r = original(*a, **k)
        if not k.get("rolled", True):
            r["rows"][0]["before"] += 1
        return r

    monkeypatch.setattr(agent, "observe", wrong)
    data = sample(5, "single")
    r = analyse("净销售额", data)
    assert r["total"]["before"] == oracle(data)[0]
    assert sum(t["name"] == "独立对账" for t in r["trace"]) == 2


def test_model_transport():
    def reply(req):
        body = json.loads(req.content)
        assert body["messages"][-1]["content"] == "净销售额"
        assert body["tools"][0]["function"]["name"] == "compare"
        args = json.dumps(
            {
                "metric": "net",
                "dimension": "category",
                "channel": None,
                "category": None,
            }
        )
        msg = {"tool_calls": [{"function": {"name": "compare", "arguments": args}}]}
        return httpx.Response(200, json={"choices": [{"message": msg}]})

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        r = analyse(
            "净销售额",
            remote=lambda q: request_tool(
                q, client, "https://example.test", "dummy", "demo"
            ),
        )
    assert r["policy"] == "model" and r["steps"][0]["axis"] == "category"


def test_wrong_scope():
    proposal = Plan(metric="net", dimension="channel", channel=None, category=None)
    assert analyse("订单量", remote=lambda q: proposal)["policy"] == "fallback"
    assert analyse("净销售额按品类", remote=lambda q: proposal)["policy"] == "fallback"
    assert analyse("耳机净销售额", remote=lambda q: proposal)["policy"] == "fallback"


def test_timeout():
    def timeout(_):
        raise httpx.ReadTimeout("test")

    assert analyse("订单量", remote=timeout)["policy"] == "fallback"


def test_no_mutation():
    data = sample()
    with database(data) as db:
        assert (
            observe(db, "net", filters={"channel": "直播间"})["rows"][0]["delta"]
            == -641700
        )
        assert (
            len(data.orders) == db.execute("select count(*) from orders").fetchone()[0]
        )


def test_api():
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        assert client.post("/analyse", json={"question": "x" * 161}).status_code == 422
        for q in QUESTIONS:
            r = client.post("/analyse", json={"question": q}).json()
            assert r["status"] == ("clarify" if q == QUESTIONS[-1] else "ok")
