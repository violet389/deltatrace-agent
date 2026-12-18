"""Bounded semantic planner. Offline by default; compatible tool-calling endpoint opt-in."""

import os
import re
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict

from ledger import DIMS, LABEL, METRICS, PERIODS
from semantic import CARDS, retrieve


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    metric: Literal["net", "gross", "refund", "orders"]
    dimension: Literal["channel", "category", "auto"]
    channel: Literal["自营站", "平台店", "直播间", "英国", "海外"] | None
    category: Literal["耳机", "键盘", "音箱", "单品订单", "多品订单"] | None

    rank: Literal["up", "down", "auto"] = "auto"
    periods: tuple[str, str] = PERIODS

    def filters(self):
        return {k: getattr(self, k) for k in DIMS if getattr(self, k)}


class Clarify(ValueError):
    pass


MONTH = re.compile(r"(?:(20\d\d)年)?(1[012]|0?[1-9])月")


def window(q, available, previous):
    found = MONTH.findall(q)
    if not found:
        prior = tuple(previous.get("periods", ()))
        if len(prior) == 2 and set(prior) <= set(available):
            return prior
        return tuple(available[-2:]) if len(available) >= 2 else PERIODS
    selected = []
    for year, m in found:
        options = [
            p
            for p in available
            if p.endswith(f"-{int(m):02d}") and (not year or p.startswith(year))
        ]
        if len(options) != 1:
            raise Clarify("月份不在数据范围内或有多个年份，请明确年月。")
        selected.append(options[0])
    if len(selected) == 1:
        y, m = map(int, selected[0].split("-"))
        prior = f"{y - (m == 1):04d}-{(m - 2) % 12 + 1:02d}"
        if prior not in available:
            raise Clarify("缺少上一个月，无法计算环比。")
        selected.insert(0, prior)
    if len(selected) != 2 or len(set(selected)) != 2:
        raise Clarify("请指定两个不同月份。")
    if "比" in q and "对比" not in q and selected[0] < selected[1]:
        raise Clarify("请按较晚月份比早期月份的顺序提问。")
    return tuple(sorted(selected))


def local(question, data=None, previous=None):
    previous = previous or {}
    dims = data.dims if data else DIMS
    available = data.periods if data else list(PERIODS)
    q = question.strip()
    periods = window(q, available, previous)
    q = MONTH.sub("", q)
    if re.search(
        r"同比|上周|昨天|今天|周末|季度|今年|去年|上月|[0-9]|[一二三四五六七八九十]+月|每天|利润|客单|转化|用户|成本|占比|退款率|预测|排除|除了|不含|不要|删除|更新|SQL|增幅|跌幅|增长率|百分比|增长速度",
        q,
        re.IGNORECASE,
    ):
        raise Clarify("只支持两个月的单指标差额比较，请确认指标与范围。")
    aliases = {k: card[0].split() for k, card in CARDS.items()}
    metrics = [
        k for k, terms in aliases.items() if any(t.lower() in q.lower() for t in terms)
    ]
    follow = bool(
        previous
        and (not metrics or re.search("那|再看|只看|换成|改看|继续|其中|还有", q))
    )
    if not metrics and follow and "销售额" not in q:
        metrics = [previous["metric"]]
    if len(metrics) != 1:
        raise Clarify(
            "请指定一个指标。销售额扣除退款吗？可选择净销售额、支付金额、退款金额或订单量。"
        )
    if data and data.public and metrics[0] not in ("orders", "gross"):
        raise Clarify("公开样本仅统计正向发票的订单量与商品金额。")
    labels = {"channel": "地区", "category": "类型"} if data and data.public else LABEL
    filters = dict(previous.get("filters", {})) if follow else {}
    if "全部" in q or "全店" in q:
        filters.clear()
    for key, opts in dims.items():
        matches = [v for v in opts if v in q]
        if len(matches) > 1:
            raise Clarify("每个维度最多选一个筛选值。")
        if labels[key] in q and not matches:
            filters.pop(key, None)
        if matches:
            filters[key] = matches[0]
    axes = [k for k, t in labels.items() if t in q and k not in filters]
    if (
        not axes
        and follow
        and previous.get("dimension") in dims
        and previous["dimension"] not in filters
    ):
        axes = [previous["dimension"]]
    up = bool(re.search("增|涨|升|多了", q))
    down = bool(re.search("降|跌|滑|减|少了", q))
    if up and down:
        raise Clarify("请一次选择一个变化方向。")
    rank = "up" if up else "down" if down else "auto"
    if not re.search("最多|最大|最高|最少|哪个|哪类|哪种|第一|最明显|最大的是", q):
        rank = "auto"
    if "最少" in q:
        raise Clarify("当前支持最大增量、最大降量或总体变化。")
    known = [
        t for values in (*aliases.values(), *dims.values()) for t in values
    ] + list(labels.values())
    known += [
        "帮我",
        "看看",
        "分析",
        "解释",
        "一下",
        "拆解",
        "变化",
        "变动",
        "波动",
        "主要",
        "原因",
        "来自",
        "影响",
        "最大",
        "哪个",
        "哪些",
        "为什么",
        "下降",
        "上升",
        "涨了",
        "跌了",
        "增长",
        "下滑",
        "减少",
        "增加",
        "怎么",
        "如何",
        "情况",
        "多少",
        "比较",
        "对比",
        "环比",
        "各",
        "按",
        "的",
        "趋势",
        "了",
        "吗",
        "呢",
        "看",
        "和",
        "从",
        "贡献",
        "比",
        "那",
        "只看",
        "再看",
        "只",
        "换成",
        "改看",
        "继续",
        "其中",
        "还有",
        "最多",
        "第一",
        "最高",
        "哪类",
        "哪种",
        "最明显",
        "哪个",
        "全部",
        "全店",
        "是",
        "上涨",
        "下跌",
        "多了",
        "少了",
        "具体",
        "分别",
        "什么",
        "多少",
        "响应",
        "这一项",
        "呀",
        "请",
        "查询",
        "每个",
    ]
    rest = re.sub(
        "|".join(map(re.escape, sorted(known, key=len, reverse=True))),
        "",
        q,
        flags=re.IGNORECASE,
    )
    if re.search(r"\w", rest) or (
        not metrics or (not q.strip("？? ") and not MONTH.findall(question))
    ):
        raise Clarify("有未识别的范围或条件，请明确指标和维度。")
    return Plan(
        metric=metrics[0],
        dimension=axes[0] if len(axes) == 1 else "auto",
        rank=rank,
        periods=periods,
        channel=filters.get("channel"),
        category=filters.get("category"),
    )


def plan(question, remote=None, data=None, previous=None):
    base = local(question, data, previous)
    if remote is None:
        return base, "local"
    try:
        if hasattr(remote, "propose"):
            proposed = remote.propose(
                question, base, retrieve(question, METRICS, base.metric)
            )
        else:
            proposed = remote(question)
        if (
            proposed.metric != base.metric
            or proposed.filters() != base.filters()
            or proposed.rank != base.rank
            or proposed.periods != base.periods
        ):
            raise ValueError("scope conflict")
        if base.dimension != "auto" and proposed.dimension != base.dimension:
            raise ValueError("dimension conflict")
        if proposed.dimension in proposed.filters():
            raise ValueError("fixed axis")
        return proposed, "model"
    except (
        httpx.HTTPError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        AttributeError,
    ):
        return base, "fallback"


def request_tool(question, client, url, key, model):
    schema = Plan.model_json_schema()
    body = {
        "model": model,
        "temperature": 0,
        "max_tokens": 200,
        "messages": [
            {
                "role": "system",
                "content": "Select one compare tool call for this two-period shop question. "
                "net=净销售额, gross=支付金额, refund=退款金额, orders=订单量. "
                "channel=渠道, category=品类. Use null for absent filters, auto for no dimension. "
                "Return no call on ambiguity or unsupported conditions. Do not generate SQL.",
            },
            {"role": "user", "content": question},
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "compare",
                    "description": "Analyse one shop metric",
                    "parameters": schema,
                },
            }
        ],
    }
    headers = {"Authorization": "Bearer " + key} if key else {}
    resp = client.post(url, json=body, headers=headers)
    resp.raise_for_status()
    calls = resp.json()["choices"][0]["message"].get("tool_calls", [])
    if len(calls) != 1 or calls[0]["function"]["name"] != "compare":
        raise ValueError("invalid tool")
    return Plan.model_validate_json(calls[0]["function"]["arguments"])


def configured_model(question):
    url = os.environ["DELTA_ENDPOINT"]
    parsed = httpx.URL(url)
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.host in {"127.0.0.1", "localhost", "::1"}
    ):
        raise ValueError("HTTPS or loopback only")
    with httpx.Client(timeout=12, follow_redirects=False, trust_env=False) as client:
        return request_tool(
            question, client, url, os.getenv("DELTA_KEY", ""), os.environ["DELTA_MODEL"]
        )
