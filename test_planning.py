import json

import httpx
import pytest

from agent import analyse
from ledger import Ledger
from planner import local
from reasoner import DeepSeek
from reviewer import verify


def mock(actions, **kw):
    calls = []

    def reply(req):
        assert str(req.url) == "https://api.deepseek.com/chat/completions"
        spec = json.loads(req.content)
        assert (
            spec["model"] == "deepseek-flash"
            and spec["max_tokens"] <= 400
            and spec["thinking"]["type"] == "disabled"
        )
        assert "Bearer" not in str(spec) and "2026-10" not in str(spec.get("tools"))
        calls.append(spec)
        n, args = actions[len(calls) - 1]
        if n == "timeout":
            raise httpx.ReadTimeout("mock")
        if n == "limit":
            return httpx.Response(429, json={})
        return httpx.Response(
            200,
            json={
                "usage": {"prompt_tokens": 80, "completion_tokens": 10},
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {"function": {"name": n, "arguments": json.dumps(args)}}
                            ]
                        }
                    }
                ],
            },
        )

    return DeepSeek("dummy", transport=httpx.MockTransport(reply), **kw), calls


def test_tool_loop():
    brain, calls = mock(
        [
            ("lookup", {"metric": "net"}),
            ("compare", {"metric": "net", "dimension": "auto"}),
            ("drill", {"axis": "channel"}),
            ("review", {"decision": "pass"}),
        ]
    )
    r = analyse("净销售额", remote=brain)
    assert r["policy"] == "model" and r["model_stats"]["requests"] == 4
    assert r["model_stats"]["output_tokens"] == 40
    assert "观察" in str(calls[1]) and "已核实" in str(calls[2])
    assert r["steps"][0]["axis"] == "channel"


def test_abstain():
    brain, _ = mock(
        [
            ("compare", {"metric": "net", "dimension": "channel"}),
            ("review", {"decision": "abstain"}),
        ]
    )
    assert analyse("净销售额", remote=brain)["status"] == "blocked"


@pytest.mark.parametrize("mode", ["limit", "timeout", "wrong_name"])
def test_bad_remote(mode):
    brain, calls = mock([(mode, {}), (mode, {})])
    assert analyse("净销售额", remote=brain)["policy"] == "fallback"
    assert len(calls) <= 2


def test_no_budget():
    brain, calls = mock([], budget=1)
    assert analyse("订单量", remote=brain)["policy"] == "fallback" and not calls


def test_repair():
    brain, _ = mock(
        [
            ("compare", {"metric": "orders", "dimension": "channel"}),
            ("compare", {"metric": "net", "dimension": "channel"}),
        ]
    )
    r = analyse("净销售额按渠道", remote=brain, team=False)
    assert r["policy"] == "model" and r["model_stats"]["requests"] == 2


def test_no_scope_widening():
    brain, calls = mock([])
    assert (
        analyse("未知区域的订单量", remote=brain)["status"] == "clarify" and not calls
    )


def test_critic():
    from ledger import sample

    r = analyse("净销售额", team=False)
    r["steps"][0]["rows"].reverse()
    assert verify(sample(), local("净销售额"), r) == "分组方向与目标不一致"


def test_no_growth():
    data = Ledger(
        [(1, "2026-10", "直播间", "耳机", 300), (2, "2026-11", "直播间", "耳机", 200)],
        [],
    )
    assert "没有增长" in analyse("哪个渠道净销售额增长最多", data)["summary"]


def test_new_months():
    data = Ledger(
        [(1, "2025-12", "直播间", "耳机", 300), (2, "2026-01", "直播间", "耳机", 200)],
        [],
    )
    assert analyse("2026年1月耳机支付金额", data)["total"]["delta"] == -100


@pytest.mark.parametrize("index", range(18))
def test_semantics(index):
    from bench import CASES

    q, label, amount = CASES[index]
    r = analyse(q)
    if amount is None:
        assert r["status"] == "clarify"
    elif label:
        assert r["steps"][0]["rows"][0]["key"] == label
        assert r["steps"][0]["rows"][0]["delta"] == amount
    else:
        assert r["total"]["delta"] == amount


def test_model_clarification_requires_confirmation():
    brain, calls = mock(
        [
            (
                "suggest",
                {
                    "metric": "orders",
                    "axis": "channel",
                    "rank": "up",
                    "channel": "全部",
                    "category": "全部",
                },
            )
        ]
    )
    reply = analyse("哪个销售来源的新单涨得猛？", remote=brain)
    assert reply["status"] == "clarify" and "evidence" not in reply
    assert len(calls) == 1 and analyse(reply["proposal"])["status"] == "ok"


def test_fixed_sql_templates_execute():
    from ledger import METRICS, database, sample
    from semantic import retrieve

    with database(sample()) as db:
        for metric in METRICS:
            recipe = retrieve("分析", METRICS, metric)[0]
            assert recipe["metric"] == metric
            assert db.execute(recipe["template"], db.periods).fetchall()


def test_sql_fault_recovery(monkeypatch):
    import sqlite3

    import agent

    original = agent.observe

    def error_on_direct(*args, **kwargs):
        if not kwargs.get("rolled", True):
            raise sqlite3.OperationalError("instrumented direct failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(agent, "observe", error_on_direct)
    result = analyse("订单量")
    assert result["status"] == "ok"
    assert any(t["name"] == "修正规划" for t in result["trace"])
