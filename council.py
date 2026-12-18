"""Opt-in two-endpoint protocol for synthetic CLI questions only."""

import os
import re
from concurrent.futures import ThreadPoolExecutor

from reasoner import DeepSeek, choices, tool


class LocalWorker(DeepSeek):
    @property
    def extra_body(self):
        return {}

    def __init__(self, port, model, limit, transport=None):
        if not 1024 <= port <= 65535 or not re.fullmatch(
            r"[a-zA-Z0-9_./:-]{1,100}", model
        ):
            raise ValueError("invalid local worker configuration")
        super().__init__("local-only", transport=transport, limit=limit)
        self.endpoint = f"http://127.0.0.1:{port}/v1/chat/completions"
        self.model = model

    def interpret(self, question, base):
        # Do not show the planner's response, chosen metric or recommended ranking.
        _, result = self.call(
            "你是口径审查员。独立判断问题的指标和排序。仅明确问最大增量或最大降量时选 up 或 down，其余选 auto。不确定就选 unknown。",
            {
                "问题": question,
                "已固定的筛选": base.filters(),
                "比较月份": base.periods,
            },
            [
                tool(
                    "interpret",
                    {
                        "metric": choices(
                            "net", "gross", "refund", "orders", "unknown"
                        ),
                        "rank": choices("auto", "up", "down"),
                    },
                )
            ],
        )
        return result


class Council:
    strict = True

    def __init__(self, planner, critic):
        if planner.endpoint == critic.endpoint:
            raise ValueError("two separate local endpoints required")
        self.planner, self.critic = planner, critic

    @classmethod
    def configured(cls):
        return cls(
            *(
                LocalWorker(
                    int(os.environ["DT_" + role + "_PORT"]),
                    os.environ["DT_" + role + "_MODEL"],
                    limit,
                )
                for role, limit in [("PLANNER", 3), ("CRITIC", 2)]
            )
        )

    @property
    def stats(self):
        roles = {"planner": self.planner.stats, "critic": self.critic.stats}
        return {
            **{
                k: sum(s[k] for s in roles.values())
                for k in ("requests", "input_tokens", "output_tokens")
            },
            "roles": roles,
        }

    def propose(self, question, base, cards):
        with ThreadPoolExecutor(max_workers=2) as pool:
            proposal = pool.submit(self.planner.propose, question, base, cards)
            independent = pool.submit(self.critic.interpret, question, base)
            proposed = proposal.result()
            if independent.result() != {
                "metric": proposed.metric,
                "rank": proposed.rank,
            }:
                raise ValueError("independent scope disagreement")
            return proposed

    def decide(self, total, axes):
        return self.planner.decide(total, axes)

    def review(self, metric, totals, detail):
        return self.critic.review(metric, totals, detail)
