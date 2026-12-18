"""Run acceptance sets without external calls. Explicit --retail for the private local extract."""

import argparse
import json
import statistics
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import perf_counter

from fastapi.testclient import TestClient

from agent import analyse
from ledger import Ledger
from service import create
from storage import Limits, Store

CASES = [
    ("哪个渠道净销售额增长最多？", "平台店", 16000),
    ("哪个渠道净销售额增长最大？", "平台店", 16000),
    ("哪个渠道净销售额下降最大？", "直播间", -641700),
    ("11月净销售额比10月下降了多少？", None, -670900),
    ("直播间耳机净销售额", None, -435000),
    ("按渠道分析净销售额", None, -670900),
    ("平台店净销售额", None, 16000),
    ("自营站实收", None, -45200),
    ("直播间订单量怎么变化", None, -26),
    ("退款金额", None, 180900),
    ("耳机支付金额按渠道分析", None, -372200),
    ("销售额怎么样？", None, None),
    ("净销售额同比", None, None),
    ("利润率", None, None),
    ("2019年订单量", None, None),
    ("平台店和自营站净销售额", None, None),
    ("订单量和支付金额", None, None),
    ("不含耳机的净收入", None, None),
]


def acceptance():
    rows = []
    for q, label, amount in CASES:
        r = analyse(q)
        answer = (
            r["steps"][0]["rows"][0] if label and r.get("steps") else r.get("total", {})
        )
        passed = (
            r["status"] == "clarify"
            if amount is None
            else r["status"] == "ok"
            and answer.get("delta") == amount
            and (not label or answer.get("key") == label)
        )
        rows.append(
            {
                "question": q,
                "expected": [label, amount],
                "status": r["status"],
                "summary": r["summary"],
                "passed": passed,
            }
        )
    return rows


def retail():
    source = json.loads(Path("local/retail.json").read_text(encoding="utf8"))
    data = Ledger(source["orders"], [], True)
    cases = []
    for m in range(2, 12):
        for metric, ref in [("订单量", "counts"), ("商品金额", "gross")]:
            q = f"{m}月比{m - 1}月{metric}变化多少"
            r = analyse(q, data)
            expected = [source[ref][f"2011-{k:02d}"] for k in (m - 1, m)]
            actual = [r["total"][k] for k in ("before", "after")]
            cases.append(
                {
                    "question": q,
                    "expected": expected,
                    "actual": actual,
                    "passed": expected == actual,
                }
            )
            for region, values in source["regional"].items():
                follow = f"那只看{region}呢"
                branch = analyse(follow, data, previous=r["memory"])
                actual = [branch["total"][k] for k in ("before", "after")]
                expected = [values[ref][f"2011-{k:02d}"] for k in (m - 1, m)]
                cases.append(
                    {
                        "question": q + " → " + follow,
                        "expected": expected,
                        "actual": actual,
                        "passed": expected == actual
                        and branch["periods"] == r["periods"]
                        and branch["initial"] == {"channel": region}
                        and branch["metric"] == r["metric"],
                    }
                )
    return {
        "source": "D. Chen, Online Retail, UCI, 2015, CC BY 4.0, https://doi.org/10.24432/C5BW33",
        "rows": source["lines"],
        "invoices": len(data.orders),
        "cases": cases,
    }


def pressure():
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        store = Store("sqlite:///" + Path(tmp, "bench.db").as_posix())
        with TestClient(create(store=store, limits=Limits(quota=120))) as client:

            def call(i):
                start = perf_counter()
                r = client.post("/analyse", json={"question": CASES[i % 3][0]})
                return r.is_success and r.json()["status"] == "ok", round(
                    (perf_counter() - start) * 1000
                )

            with ThreadPoolExecutor(4) as pool:
                samples = list(pool.map(call, range(40)))
        store.db.dispose()
    ms = sorted(t for _, t in samples)
    return {
        "mode": "in-process FastAPI TestClient, SQLite, local, no network",
        "workers": 4,
        "n": 40,
        "ok": sum(ok for ok, _ in samples),
        "p50_ms": statistics.median(ms),
        "p95_ms": ms[37],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--retail", action="store_true")
    args = parser.parse_args()
    Path("local").mkdir(exist_ok=True)
    rows = acceptance()
    results = {"questions": rows, "pressure": pressure()}
    if args.retail:
        results["retail"] = retail()
        rows = rows + results["retail"]["cases"]
    print(sum(r["passed"] for r in rows), len(rows), results["pressure"])
    print([r for r in rows if not r["passed"]])
    Path("validation.json" if args.retail else "local/check.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )
    if not all(r["passed"] for r in rows) or results["pressure"]["ok"] != 40:
        raise SystemExit(1)
