"""Protocol checks with fixed responses; no provider or model weights required."""

import json
from threading import Barrier

import httpx
import pytest

from agent import analyse
from council import Council, LocalWorker


def team(case):
    start = Barrier(2, timeout=5)

    def respond(request):
        role = request.url.port
        spec = json.loads(request.content)
        assert request.url.host == "127.0.0.1" and "thinking" not in spec
        tool = spec["tools"][0]["function"]["name"]
        assert (role == 9011) == (tool in ("compare", "drill"))
        if tool in ("compare", "interpret"):
            start.wait()
        if tool == "interpret":
            assert "指标卡" not in str(spec) and "已核实" not in str(spec)
            if case == "oversize":
                return httpx.Response(200, content=b"x" * 66000)
            args = {"metric": "orders" if case == "conflict" else "net", "rank": "auto"}
        elif tool == "compare":
            args = {"metric": "net", "dimension": "auto"}
        elif tool == "drill":
            args = {"axis": "channel"}
        else:
            assert tool == "review" and "净销售额为什么下降" not in str(spec)
            if case == "timeout":
                raise httpx.ReadTimeout("offline")
            if case == "invalid":
                return httpx.Response(200, json={"choices": []})
            args = {"decision": "abstain" if case == "abstain" else "pass"}
        function = {"name": tool, "arguments": json.dumps(args)}
        return httpx.Response(
            200,
            json={
                "usage": {"prompt_tokens": 10, "completion_tokens": 3},
                "choices": [{"message": {"tool_calls": [{"function": function}]}}],
            },
        )

    return Council(
        LocalWorker(9011, "alpha", 3, httpx.MockTransport(respond)),
        LocalWorker(9012, "beta", 2, httpx.MockTransport(respond)),
    )


@pytest.mark.parametrize(
    "case", ["pass", "conflict", "abstain", "timeout", "invalid", "oversize"]
)
def test_two_workers(case):
    brain = team(case)
    r = analyse("净销售额为什么下降", remote=brain)
    assert r["model_stats"]["requests"] <= 5
    if case == "pass":
        assert r["review"] == "dual" and r["total"]["delta"] == -670900
        assert brain.critic.stats["events"] == ["interpret", "review"]
        assert brain.planner.stats["events"] == ["compare", "drill"]
    else:
        assert r["status"] == "blocked" and "total" not in r and "memory" not in r
        if case in ("conflict", "oversize"):
            assert r["trace"] == [] and brain.stats["requests"] == 2


def test_endpoint_separation():
    with pytest.raises(ValueError):
        Council(LocalWorker(9011, "a", 2), LocalWorker(9011, "b", 2))
    with pytest.raises(ValueError):
        LocalWorker(80, "x", 2)


def test_ambiguous_never_called():
    brain = team("pass")
    assert analyse("利润率", remote=brain)["status"] == "clarify"
    assert not brain.stats["requests"]
