"""Fault injection: swap two segment labels while preserving all totals."""

import json
from pathlib import Path
from unittest.mock import patch

from agent import analyse
from ledger import observe, sample


def changed(*args, **kwargs):
    result = observe(*args, **kwargs)
    if len(args) > 2 and args[2] == "channel":
        a, b = result["rows"][:2]
        a["key"], b["key"] = b["key"], a["key"]
    return result


def compare_review():
    rows = []
    for seed in range(30, 40):
        data = sample(seed, "split")
        for inject in [False, True]:
            with patch("agent.observe", changed if inject else observe):
                single = analyse("净销售额按渠道", data, team=False)
                team = analyse("净销售额按渠道", data, team=True)
            rows.append(
                {
                    "seed": seed,
                    "fault": inject,
                    "sql_only": single["status"],
                    "with_critic": team["status"],
                }
            )
    return rows


if __name__ == "__main__":
    result = compare_review()
    Path("ablation.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf8"
    )
    print(
        sum(x["with_critic"] == "blocked" for x in result if x["fault"]),
        "blocked out of 10",
    )
    print(
        sum(x["sql_only"] == "blocked" for x in result if x["fault"]),
        "already blocked by SQL consistency checks",
    )
    assert all(
        (
            r["with_critic"] == "blocked"
            if r["fault"]
            else r["with_critic"] == r["sql_only"] == "ok"
        )
        for r in result
    )
