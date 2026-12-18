"""CLI-only import for normalized two-month extracts. No upload endpoint."""

import csv
import re
from collections import Counter
from pathlib import Path

from ledger import CATEGORIES, CHANNELS, Ledger


def rows(folder, name, columns):
    file = Path(folder) / name
    if file.stat().st_size > 5_000_000:
        raise ValueError("单表上限 5 MB")
    with file.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f, strict=True)
        if next(reader, None) != columns:
            raise ValueError(f"{name} 表头应为 {columns}")
        for n, row in enumerate(reader, start=2):
            if n > 20001 or len(row) != len(columns):
                raise ValueError(f"{name} 第 {n} 行格式错误或超过 2 万行")
            yield row


def number(text):
    if not text.isascii() or not text.isdigit() or len(text) > 12:
        raise ValueError("ID 和金额应为不超过 12 位的非负整数")
    return int(text)


ORDER_COLUMNS = ["oid", "period", "channel", "category", "gross"]
REFUND_COLUMNS = ["rid", "oid", "amount"]


def load(folder):
    return normalize(
        rows(folder, "orders.csv", ORDER_COLUMNS),
        rows(folder, "refunds.csv", REFUND_COLUMNS),
    )


def normalize(order_rows, refund_rows):
    orders = []
    refunds = []
    paid = {}
    seen = set()
    totals = Counter()
    for oid, period, channel, category, gross in order_rows:
        oid, gross = number(oid), number(gross)
        if (
            oid in paid
            or not re.fullmatch(r"20[0-9]{2}-(0[1-9]|1[0-2])", period)
            or channel not in CHANNELS
            or category not in CATEGORIES
        ):
            raise ValueError("重复订单或不支持的月份、渠道、品类")
        paid[oid] = gross
        orders.append((oid, period, channel, category, gross))
    for rid, oid, amount in refund_rows:
        rid, oid, amount = number(rid), number(oid), number(amount)
        if rid in seen or oid not in paid:
            raise ValueError("重复退款或缺少关联订单")
        seen.add(rid)
        totals[oid] += amount
        if totals[oid] > paid[oid]:
            raise ValueError("累计退款超过支付金额")
        refunds.append((oid, amount))
    return Ledger(orders, refunds)
