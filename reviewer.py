"""Independent Python critic. SQL code and its intermediate tables are not reused."""

from collections import Counter, defaultdict


def verify(data, plan, state):
    returned = Counter()
    for oid, amount in data.refunds:
        returned[oid] += amount
    filters = plan.filters()
    periods = plan.periods
    parent = state["total"]["delta"]
    for level in [None, *state["steps"]]:
        groups = defaultdict(lambda: [0, 0])
        for oid, month, channel, category, gross in data.orders:
            dims = {"channel": channel, "category": category}
            if month not in periods or any(dims[k] != v for k, v in filters.items()):
                continue
            value = {
                "net": gross - returned[oid],
                "gross": gross,
                "refund": returned[oid],
                "orders": 1,
            }[plan.metric]
            key = dims[level["axis"]] if level else "全部"
            groups[key][periods.index(month)] += value
        rows = level["rows"] if level else [state["total"]]
        if len(rows) != len(groups) or {r["key"] for r in rows} != groups.keys():
            return "分组集合不一致"
        for row in rows:
            a, b = groups[row["key"]]
            if [a, b, b - a] != [row[k] for k in ("before", "after", "delta")]:
                return "明细与汇总不一致"
        if level:
            direction = {"up": 1, "down": -1, "auto": 1 if parent > 0 else -1}[
                plan.rank
            ]
            if rows[0]["delta"] * direction != max(
                (b - a) * direction for a, b in groups.values()
            ):
                return "分组方向与目标不一致"
            filters[level["axis"]] = rows[0]["key"]
        parent = rows[0]["delta"]
    return None
