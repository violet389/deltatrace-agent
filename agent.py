"""An inspect → query → reconcile → replan → drill loop. No free-form SQL tool."""

import sqlite3
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from ledger import (
    DIMS,
    LABEL,
    METRICS,
    control_totals,
    database,
    observe,
    sample,
    scope,
)
from planner import Clarify, plan
from semantic import link, retrieve


class State(TypedDict, total=False):
    rank: str
    metric: str
    no_match: bool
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


def build(db, brain=None):
    def inspect(s):
        where, args = scope(s["filters"], db.periods, db.dims)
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
        try:
            r = observe(db, s["metric"], filters=s["filters"], rolled=s["rolled"])
        except sqlite3.OperationalError as error:
            if (
                getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT
                or s["rolled"]
            ):
                return {
                    "status": "blocked",
                    "trace": event(
                        s, "执行保护", "查询超出预算或预聚合执行失败，停止分析。"
                    ),
                }
            # Retry the trusted, pre-aggregated template only. Never send engine errors to an LLM.
            link(db, s["metric"])
            return {
                "status": "retry",
                "rolled": True,
                "trace": event(
                    s, "修正规划", "直接查询执行失败，核验字段并改用预聚合模板。"
                ),
            }
        found = r["periods"] == list(db.periods)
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
        sign = {"up": 1, "down": -1, "auto": 1 if s["total"]["delta"] > 0 else -1}[
            s["rank"]
        ]
        options = []
        evidence = list(s["evidence"])
        axes = s["axes"]
        if brain and len(axes) > 1:
            axes = brain.decide(s["total"], axes)
        for axis in axes:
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
        if top["delta"] * sign <= 0:
            return {
                "no_match": True,
                "axes": [],
                "evidence": evidence,
                "trace": event(s, "方向核验", "没有符合所选方向的分组。"),
            }
        selection = {**s["filters"], axis: top["key"]}
        trace = event(
            s,
            "定位贡献",
            f"按{'、'.join(db.labels[a] for a in axes)}比较指定方向的变动，优先检查「{top['key']}」。",
        )
        return {
            "steps": s["steps"] + [step],
            "axes": [a for a in DIMS if a not in selection]
            if s["rank"] == "auto"
            else [],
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
        if s.get("no_match"):
            text += "没有增长的分组。" if s["rank"] == "up" else "没有下降的分组。"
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
        if s["axes"] and (s["total"]["delta"] or s["rank"] != "auto"):
            return "explore"
        return "explain"

    g = StateGraph(State)
    for f in (inspect, query, check, explore, explain):
        g.add_node(f.__name__, f)
    g.add_edge(START, "inspect")
    g.add_edge("inspect", "query")
    g.add_conditional_edges(
        "query", lambda s: {"check": "check", "retry": "query"}.get(s["status"], END)
    )
    g.add_conditional_edges("check", route)
    g.add_conditional_edges("explore", route)
    g.add_edge("explain", END)
    return g.compile()


def analyse(
    question,
    data=None,
    remote=None,
    *,
    previous=None,
    team=True,
    emit=None,
    scope_channel=None,
):
    data = data if data is not None else sample()
    try:
        p, policy = plan(question, remote, data, previous)
    except Clarify as exc:
        answer = {"status": "clarify", "summary": str(exc), "trace": []}
        if (
            hasattr(remote, "suggest")
            and not data.public
            and not scope_channel
            and not previous
            and not any(
                x in question
                for x in (
                    "未知",
                    "销售额怎么样",
                    "同比",
                    "删除",
                    "利润",
                    "率",
                    "月",
                    "排除",
                    "不含",
                )
            )
        ):
            candidate = remote.suggest(question, retrieve(question, METRICS))
            if candidate:
                answer["proposal"] = candidate
                answer["summary"] += (
                    " 若下面的口径与所有筛选条件一致，请重新提交该问题确认："
                    + candidate
                )
        return answer
    strict = getattr(remote, "strict", False) is True
    if strict and (policy != "model" or not team):
        return {
            "status": "blocked",
            "summary": "双端口径不一致或规划不可用，请人工确认。",
            "trace": [],
            "model_stats": remote.stats,
        }
    if scope_channel:
        if p.channel and p.channel != scope_channel:
            return {"status": "forbidden", "summary": "渠道超出授权范围", "trace": []}
        p = p.model_copy(
            update={
                "channel": scope_channel,
                "dimension": "auto" if p.dimension == "channel" else p.dimension,
            }
        )
    axes = [a for a in DIMS if a not in p.filters() and p.dimension in ("auto", a)]
    brain = remote if policy == "model" and hasattr(remote, "decide") else None
    labels = {"channel": "地区", "category": "类型"} if data.public else LABEL
    cards = retrieve(
        question, ("orders", "gross") if data.public else METRICS, p.metric
    )
    with database(data, p.periods) as db:
        db.labels = labels
        columns = link(db, p.metric)
        initial = {
            "metric": p.metric,
            "filters": p.filters(),
            "axes": axes,
            "rank": p.rank,
            "trace": [
                {
                    "name": "制定计划",
                    "text": {
                        "local": "本地规则",
                        "model": "模型规划",
                        "fallback": "回退本地规则",
                    }[policy]
                    + " · "
                    + METRICS[p.metric]
                    + " · "
                    + cards[0]["definition"],
                }
            ],
            "steps": [],
            "policy": policy,
        }
        seen = 0
        for s in build(db, brain).stream(
            initial, config={"recursion_limit": 10}, stream_mode="values"
        ):
            if emit:
                for t in s["trace"][seen:]:
                    emit(t)
            seen = len(s["trace"])
    if s["status"] != "ok":
        return {
            "status": s["status"],
            "trace": s["trace"],
            "summary": "数据不足或对账失败，未生成分析。",
        }
    if team:
        # Review on raw rows, independently of the SQL layer (and before releasing a report).
        from reviewer import verify

        failure = verify(data, p, s)
        if failure:
            return {
                "status": "blocked",
                "summary": "独立复核未通过，暂停输出。",
                "trace": event(s, "独立复核", failure),
            }
        if brain:
            verdict = brain.review(
                p.metric,
                s["total"],
                dict(
                    s["detail"],
                    delta=s["steps"][-1]["rows"][0]["delta"]
                    if s["steps"]
                    else s["total"]["delta"],
                ),
            )
            if verdict == "abstain" or (strict and verdict != "pass"):
                return {
                    "status": "blocked",
                    "summary": "模型复核未通过，请人工检查。",
                    "model_stats": remote.stats,
                    "trace": s["trace"],
                }
        s["review"] = "dual" if strict else "independent"
    s["initial"] = p.filters()
    s["periods"] = list(p.periods)
    s["labels"] = labels
    s["currency"] = "GBP" if data.public else "CNY"
    if data.public:
        s["summary"] = (
            s["summary"].replace("¥", "£").replace("支付金额", "正向商品金额")
        )
    s["memory"] = {
        "metric": p.metric,
        "dimension": p.dimension,
        "filters": p.filters(),
        "periods": list(p.periods),
    }
    s["catalog"] = {"columns": columns, "cards": cards}
    if hasattr(remote, "stats"):
        s["model_stats"] = remote.stats
    return s
