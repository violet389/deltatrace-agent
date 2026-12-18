"""Bounded semantic planner. Offline by default; compatible tool-calling endpoint opt-in."""

import os
import re
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict

from ledger import DIMS, LABEL


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    metric: Literal["net", "gross", "refund", "orders"]
    dimension: Literal["channel", "category", "auto"]
    channel: Literal["自营站", "平台店", "直播间"] | None
    category: Literal["耳机", "键盘", "音箱"] | None

    def filters(self):
        return {k: getattr(self, k) for k in DIMS if getattr(self, k)}


class Clarify(ValueError):
    pass


def local(question):
    if re.search(
        "同比|上周|昨天|今天|周末|季度|今年|去年|上月|[0-9]|[一二三四五六七八九十]+月|每天|利润|客单|转化|用户|成本|占比|退款率|预测|排除|除了|不含|不要|对比.*和|删除|更新|SQL",
        question,
        re.IGNORECASE,
    ):
        raise Clarify(
            "当前仅支持演示期 11 月与 10 月的单指标比较，可按渠道或品类分析。"
        )
    aliases = {
        "net": ["净销售额", "净销售", "净收入", "扣除退款", "实收"],
        "gross": ["支付金额", "支付额", "成交额", "GMV", "毛销售"],
        "refund": ["退款额", "退款金额", "退了多少钱"],
        "orders": ["订单量", "订单数", "单量", "多少单"],
    }
    metrics = [
        k
        for k, terms in aliases.items()
        if any(t.lower() in question.lower() for t in terms)
    ]
    if len(metrics) != 1:
        raise Clarify(
            "请指定一个指标。销售额扣除退款吗？可选择净销售额、支付金额、退款金额或订单量。"
        )
    filters = {}
    for key, opts in DIMS.items():
        matches = [v for v in opts if v in question]
        if len(matches) > 1:
            raise Clarify("每个维度最多选一个筛选值，或直接按该维度拆解。")
        filters[key] = matches[0] if matches else None
    dims = [k for k, label in LABEL.items() if label in question and not filters[k]]
    # Reject unknown content instead of silently widening the filter.
    known = [x for values in aliases.values() for x in values] + [
        x for values in DIMS.values() for x in values
    ]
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
        "渠道",
        "品类",
        "趋势",
        "了",
        "吗",
        "呢",
        "看",
        "和",
        "从",
        "贡献",
    ]
    rest = re.sub(
        "|".join(map(re.escape, sorted(known, key=len, reverse=True))),
        "",
        question,
        flags=re.IGNORECASE,
    )
    if re.search(r"[\w]", rest):
        raise Clarify("有未识别的范围或条件，请使用渠道、品类或页面示例重新提问。")
    return Plan(
        metric=metrics[0], dimension=dims[0] if len(dims) == 1 else "auto", **filters
    )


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


def plan(question, remote=None):
    base = local(question)
    if remote is None:
        return base, "local"
    try:
        proposed = remote(question)
        # Deterministic extraction binds explicit scope. Model can only rank unspecified dimensions.
        if proposed.metric != base.metric or proposed.filters() != base.filters():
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
