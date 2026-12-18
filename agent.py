"""An inspect → query → reconcile → replan → drill loop. No free-form SQL tool."""

from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from ledger import (
    DIMS,
    LABEL,
    METRICS,
    PERIODS,
    control_totals,
    database,
    observe,
    sample,
    scope,
)
from planner import Clarify, plan


class State(TypedDict, total=False):
    metric: str
    filters: dict
    axes: list
    trace: list
    evidence: list
    reconciled: dict
    verified: bool
    rolled: bool
    status: str
    total: dict
    steps: list
    detail: dict
    summary: str
    policy: str


def fmt(metric, cents):
    return f"{cents:,} 单" if metric == "orders" else f"¥{cents / 100:,.2f}"


def event(s, name, text):
    return s["trace"] + [{"name": name, "text": text}]


def build(db):
    def inspect(s):
        where, args = scope(s["filters"])
        sql = (
            "SELECT COUNT(*) FROM (SELECT r.oid FROM refunds r JOIN orders o ON o.oid=r.oid "
            "WHERE " + where + " GROUP BY r.oid HAVING COUNT(*)>1)"
        )
        count = db.execute(sql, args).fetchone()[0]
        rolled = bool(count and s["metric"] in ("net", "refund"))
        info = f"发现 {count} 笔订单有多次退款。" + (
            "先按订单汇总退款再关联。" if rolled else "沿用最短查询路径。"
        )
        return {
            "rolled": rolled,
            "trace": event(s, "检查关联", info),
            "evidence": [
                {
                    "tool": "检查退款粒度",
                    "sql": sql,
                    "params": args,
                    "rows": [{"count": count}],
                }
            ],
        }

    def query(s):
        r = observe(db, s["metric"], filters=s["filters"], rolled=s["rolled"])
        found = r["periods"] == list(PERIODS)
        return {
            "total": r["rows"][0] if found else {},
            "status": "check" if found else "empty",
            "evidence": s["evidence"] + [dict(r, tool="查询两期总量")],
            "trace": event(
                s,
                "查询总量",
                "已读取两期数据。" if found else "缺少可比月份，停止分析。",
            ),
        }

    def check(s):
        controls = control_totals(db, s["metric"], s["filters"])
        ok = controls == [s["total"][k] for k in ("before", "after")]
        status = "verified" if ok else ("blocked" if s["rolled"] else "retry")
        return {
            "verified": ok,
            "reconciled": dict(s["total"]) if ok else {},
            "status": status,
            "rolled": s["rolled"] or not ok,
            "trace": event(
                s,
                "独立对账",
                "订单与退款分别求和，两期均一致。"
                if ok
                else (
                    "对账失败，改用预聚合后再试一次。"
                    if status == "retry"
                    else "再次核对失败，不输出结论。"
                ),
            ),
        }

    def explore(s):
        metric = s["metric"]
        sign = 1 if s["total"]["delta"] > 0 else -1
        options = []
        evidence = list(s["evidence"])
        for axis in s["axes"]:
            r = observe(db, metric, axis, s["filters"], s["rolled"])
            evidence.append(dict(r, tool="按" + LABEL[axis] + "拆解"))
            if any(
                sum(x[k] for x in r["rows"]) != s["total"][k]
                for k in ("before", "after")
            ):
                return {
                    "status": "blocked",
                    "trace": event(s, "分组对账", "分组不闭合，停止分析。"),
                }
            rows = sorted(r["rows"], key=lambda v: -sign * v["delta"])
            options.append({"axis": axis, "rows": rows})
        step = max(options, key=lambda v: sign * v["rows"][0]["delta"])
        axis = step["axis"]
        top = step["rows"][0]
        selection = {**s["filters"], axis: top["key"]}
        trace = event(
            s,
            "定位贡献",
            f"按{'、'.join(LABEL[a] for a in s['axes'])}比较同向变动，优先检查「{top['key']}」。",
        )
        return {
            "steps": s["steps"] + [step],
            "axes": [a for a in DIMS if a not in selection],
            "filters": selection,
            "total": top,
            "evidence": evidence,
            "trace": trace,
        }

    def explain(s):
        metric = s["metric"]
        evidence = list(s["evidence"])
        detail = {}
        if metric == "net":
            for m in ("gross", "refund"):
                r = observe(db, m, filters=s["filters"], rolled=True)
                evidence.append(dict(r, tool="核算" + METRICS[m]))
                detail[m] = r["rows"][0]["delta"]
            if detail["gross"] - detail["refund"] != s["total"]["delta"]:
                return {
                    "status": "blocked",
                    "trace": event(s, "核算失败", "明细未闭合。"),
                }
        full = s["reconciled"]
        change = full["delta"]
        direction = "增加" if change > 0 else ("减少" if change < 0 else "持平")
        text = (
            METRICS[metric]
            + direction
            + (fmt(metric, abs(change)) if change else "")
            + "。"
        )
        for index, step in enumerate(s["steps"]):
            row = step["rows"][0]
            label = ("其中" if index == 0 else "该分组内") + row["key"]
            text += (
                label
                + ("增加" if row["delta"] > 0 else "减少")
                + fmt(metric, abs(row["delta"]))
                + "。"
            )
        return {
            "status": "ok",
            "summary": text,
            "total": full,
            "detail": detail,
            "evidence": evidence,
            "trace": event(
                s, "生成报告", "各层分组与上层总额一致。贡献分解仅描述金额或数量变化。"
            ),
        }

    def route(s):
        if s["status"] == "retry":
            return "query"
        if s["status"] == "blocked":
            return END
        if s["axes"] and s["total"]["delta"]:
            return "explore"
        return "explain"

    g = StateGraph(State)
    for f in (inspect, query, check, explore, explain):
        g.add_node(f.__name__, f)
    g.add_edge(START, "inspect")
    g.add_edge("inspect", "query")
    g.add_conditional_edges(
        "query", lambda s: "check" if s["status"] == "check" else END
    )
    g.add_conditional_edges("check", route)
    g.add_conditional_edges("explore", route)
    g.add_edge("explain", END)
    return g.compile()


def analyse(question, data=None, remote=None):
    try:
        p, policy = plan(question, remote)
    except Clarify as exc:
        return {"status": "clarify", "summary": str(exc), "trace": []}
    axes = [a for a in DIMS if a not in p.filters() and p.dimension in ("auto", a)]
    with database(data if data is not None else sample()) as db:
        s = build(db).invoke(
            {
                "metric": p.metric,
                "filters": p.filters(),
                "axes": axes,
                "trace": [
                    {
                        "name": "制定计划",
                        "text": {
                            "local": "本地规则",
                            "model": "模型规划",
                            "fallback": "模型异常，回退本地规则",
                        }[policy]
                        + " · "
                        + METRICS[p.metric],
                    }
                ],
                "steps": [],
                "policy": policy,
            },
            config={"recursion_limit": 10},
        )
    if s["status"] != "ok":
        return {
            "status": s["status"],
            "trace": s["trace"],
            "summary": "数据不足或对账失败，未生成分析。",
        }
    s["initial"] = p.filters()
    s["periods"] = list(PERIODS)
    return s
