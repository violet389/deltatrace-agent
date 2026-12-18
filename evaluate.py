"""Compare the full local graph to a naive join on independent synthetic ledgers."""

import json
from pathlib import Path

from agent import analyse
from ledger import PERIODS, database, sample


def oracle(data):
    periods = {oid: period for oid, period, *_ in data.orders}
    return [
        sum(o[-1] for o in data.orders if o[1] == month)
        - sum(amount for oid, amount in data.refunds if periods[oid] == month)
        for month in PERIODS
    ]


def compare(data):
    expected = oracle(data)
    with database(data) as db:
        naive = [
            x[1]
            for x in db.execute("""
            SELECT period,SUM(gross)-COALESCE(SUM(amount),0)
            FROM orders LEFT JOIN refunds USING(oid) GROUP BY period ORDER BY period
        """)
        ]
    out = analyse("净销售额为什么下降？", data)
    actual = (
        [out["total"][k] for k in ("before", "after")]
        if out["status"] == "ok"
        else None
    )
    return {
        "oracle": expected,
        "naive": naive,
        "agent": actual,
        "direct_ok": naive == expected,
        "agent_ok": actual == expected,
        "reversed": (naive[1] - naive[0]) * (expected[1] - expected[0]) < 0,
    }


def evaluate():
    cases = [
        dict(group=group, seed=seed, **compare(sample(seed, group)))
        for group in ("none", "single", "split")
        for seed in range(100, 110)
    ]
    summary = {
        k: sum(x[k] for x in cases) for k in ("direct_ok", "agent_ok", "reversed")
    }
    return {
        "protocol": "Synthetic two-month net sales totals in cents, exact match for BOTH months. "
        "Fixed question, local rule policy. No model, no implied real-world accuracy.",
        "n": len(cases),
        **summary,
        "demo": compare(sample()),
        "cases": cases,
    }


if __name__ == "__main__":
    report = evaluate()
    print({k: v for k, v in report.items() if k != "cases"})
    Path(__file__).with_name("results.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
