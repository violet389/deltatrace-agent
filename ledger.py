"""Synthetic two-period shop. Money stays in integer cents throughout."""

import random
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass

CHANNELS = ("自营站", "平台店", "直播间")
CATEGORIES = ("耳机", "键盘", "音箱")
DIMS = {"channel": CHANNELS, "category": CATEGORIES}
METRICS = {
    "net": "净销售额",
    "gross": "支付金额",
    "refund": "退款金额",
    "orders": "订单量",
}
LABEL = {"channel": "渠道", "category": "品类"}
PERIODS = ("2026-10", "2026-11")


@dataclass
class Ledger:
    orders: list
    refunds: list
    public: bool = False

    @property
    def periods(self):
        return sorted({o[1] for o in self.orders})

    @property
    def dims(self):
        return (
            {"channel": ("英国", "海外"), "category": ("单品订单", "多品订单")}
            if self.public
            else DIMS
        )


class Connection(sqlite3.Connection):
    periods = PERIODS
    dims = DIMS


def sample(seed=17, scenario="demo"):
    """Order cohort accounting. Each order has one category; multiple refunds are legal."""
    rng = random.Random(seed)
    orders, refunds = [], []
    for period in PERIODS:
        for channel in CHANNELS:
            for category in CATEGORIES:
                n = rng.randint(25, 38)
                if scenario == "demo":
                    n = 34 if period == PERIODS[0] else 35
                    if channel == "直播间" and period == PERIODS[1]:
                        n = 14 if category == "耳机" else 31
                for i in range(n):
                    oid = len(orders) + 1
                    gross = rng.choice([159, 199, 229, 259]) * 100
                    orders.append((oid, period, channel, category, gross))
                    k = rng.choice([0, 0, 0, 1])
                    if scenario == "demo":
                        k = 2 if period == PERIODS[1] and i < 5 else int(i % 5 == 0)
                    elif scenario == "split":
                        k = rng.choice([0, 0, 1, 2, 3])
                    elif scenario == "none":
                        k = 0
                    for _ in range(k):
                        refunds.append((oid, rng.randint(5, 40) * 100))
    return Ledger(orders, refunds)


@contextmanager
def database(data, periods=PERIODS):
    con = sqlite3.connect(":memory:", factory=Connection)
    con.periods = tuple(periods)
    con.dims = data.dims
    try:
        con.executescript("""
        PRAGMA foreign_keys=ON;
        CREATE TABLE orders (oid INTEGER PRIMARY KEY, period TEXT, channel TEXT, category TEXT,
                             gross INTEGER CHECK(gross >= 0));
        CREATE TABLE refunds (oid INTEGER REFERENCES orders(oid), amount INTEGER CHECK(amount >= 0));
        CREATE INDEX refund_orders ON refunds(oid);
        """)
        con.executemany("INSERT INTO orders VALUES(?,?,?,?,?)", data.orders)
        con.executemany("INSERT INTO refunds VALUES(?,?)", data.refunds)
        con.commit()
        con.execute("PRAGMA query_only=ON")
        if hasattr(con, "enable_load_extension"):
            con.enable_load_extension(False)
        remaining = iter(range(20000))
        con.set_progress_handler(lambda: int(next(remaining, None) is None), 1000)
        yield con
    finally:
        con.close()


def scope(filters, periods=PERIODS, dims=DIMS):
    if not filters.keys() <= DIMS.keys() or any(
        v not in dims[k] for k, v in filters.items()
    ):
        raise ValueError("无效筛选条件")
    return " AND ".join(["period IN (?,?)"] + [f"o.{k}=?" for k in filters]), [
        *periods,
        *filters.values(),
    ]


def compile_query(metric, dimension, filters, rolled, periods=PERIODS, dims=DIMS):
    """SQL identifiers come exclusively from fixed enums. No model SQL endpoint."""
    if dimension is not None and dimension not in DIMS:
        raise ValueError("未知维度")
    where, args = scope(filters, periods, dims)
    field = "o." + dimension if dimension else "'全部'"
    expr = {
        "gross": "SUM(o.gross)",
        "refund": "COALESCE(SUM(r.amount),0)",
        "net": "SUM(o.gross) - COALESCE(SUM(r.amount),0)",
        "orders": "COUNT(*)",
    }[metric]
    sql = f"SELECT period, {field} AS segment, {expr} AS value\nFROM orders o"
    if metric in ("net", "refund"):
        source = (
            "(SELECT oid, SUM(amount) amount FROM refunds GROUP BY oid)"
            if rolled
            else "refunds"
        )
        sql += f"\nLEFT JOIN {source} r ON o.oid=r.oid"
    return sql + f"\nWHERE {where}\nGROUP BY 1, 2 ORDER BY 1, 2", args


def observe(db, metric, dimension=None, filters=None, rolled=True):
    filters = filters or {}
    sql, params = compile_query(metric, dimension, filters, rolled, db.periods, db.dims)
    cells = {}
    seen = set()
    for period, key, value in db.execute(sql, params):
        seen.add(period)
        cells.setdefault(key, [0, 0])[db.periods.index(period)] = value
    rows = [
        {"key": key, "before": a, "after": b, "delta": b - a}
        for key, (a, b) in sorted(cells.items())
    ]
    return {"sql": sql, "params": params, "rows": rows, "periods": sorted(seen)}


def control_totals(db, metric, filters):
    # Independent reconciliation without summing a joined order column.
    where, params = scope(filters, db.periods, db.dims)
    totals = []
    for month in db.periods:
        clause = where + " AND o.period=?"
        args = params + [month]
        n, gross = db.execute(
            "SELECT count(*), COALESCE(sum(gross),0) FROM orders o WHERE " + clause,
            args,
        ).fetchone()
        refund = db.execute(
            "SELECT COALESCE(sum(amount),0) FROM refunds WHERE oid IN "
            "(SELECT oid FROM orders o WHERE " + clause + ")",
            args,
        ).fetchone()[0]
        totals.append(
            {"net": gross - refund, "gross": gross, "refund": refund, "orders": n}[
                metric
            ]
        )
    return totals
