"""Retrieval over approved metric cards, schema metadata and reviewed query recipes."""

import re
from collections import Counter
from math import log

from ledger import METRICS, compile_query

# Only reviewed, parameterized patterns enter the planner context.
CARDS = {
    "net": (
        "净销售额 净收入 到手 实收 扣除退款 净销 回款",
        "订单支付减订单累计退款",
        "orders.gross refunds.amount refunds.oid",
        "净销售额为什么下降",
    ),
    "gross": (
        "支付金额 销售总额 成交额 GMV 实付 毛销售 商品金额",
        "订单原始支付，不扣退款",
        "orders.gross",
        "哪个渠道成交额增长最多",
    ),
    "refund": (
        "退款额 退款金额 退了多少钱 退款支出 退回",
        "按订单归属期汇总退款",
        "refunds.amount refunds.oid",
        "按品类看退款额",
    ),
    "orders": (
        "订单量 订单数 单量 多少单 下单数 单数",
        "按订单计数",
        "orders.oid",
        "哪个渠道单量下滑最多",
    ),
}


def tokens(text):
    s = text.lower()
    return Counter(
        re.findall(r"[a-z_]+|[\u4e00-\u9fff]", s)
        + re.findall(r"(?=([\u4e00-\u9fff]{2}))", s)
    )


def retrieve(q, available, preferred=None):
    docs = {k: tokens(" ".join(CARDS[k])) for k in available}
    query = tokens(q)

    def score(k):
        return sum(
            log(1 + (len(docs) + 1) / (1 + sum(t in d for d in docs.values())))
            * (2 if len(t) > 1 else 1)
            * docs[k][t]
            / (1 + docs[k][t])
            for t in query
        )

    order = sorted(docs, key=lambda k: (k == preferred, score(k)), reverse=True)
    return [
        {
            "metric": k,
            "name": METRICS[k],
            "definition": CARDS[k][1],
            "columns": CARDS[k][2],
            "example": CARDS[k][3],
            "template": compile_query(
                k,
                "channel"
                if "渠道" in CARDS[k][3]
                else "category"
                if "品类" in CARDS[k][3]
                else None,
                {},
                True,
            )[0],
        }
        for k in order[:2]
    ]


def link(db, metric):
    schema = {
        t: {r[1] for r in db.execute(f'PRAGMA table_info("{t}")')}
        for t in ("orders", "refunds")
    }
    columns = [
        "orders.oid",
        "orders.period",
        "orders.channel",
        "orders.category",
        *CARDS[metric][2].split(),
    ]
    for c in columns:
        t, f = c.split(".")
        if f not in schema[t]:
            raise ValueError("缺少指标依赖字段")
    return sorted(set(columns))
