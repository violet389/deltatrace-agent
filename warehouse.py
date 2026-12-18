"""Operator-only extract. Use a tenant-specific read-only view or SQLite file."""

import json
import os
import sqlite3
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import column, create_engine, select, table
from sqlalchemy.engine import make_url
from sqlalchemy.sql import quoted_name

from importer import ORDER_COLUMNS, REFUND_COLUMNS, normalize
from ledger import CATEGORIES, CHANNELS

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")]


class Relation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Identifier
    columns: dict[Identifier, Identifier]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")
    namespace: Identifier
    orders: Relation
    refunds: Relation
    channels: dict[str, str] = {}
    categories: dict[str, str] = {}

    def statement(self, kind, fields):
        rel = getattr(self, kind)
        if set(rel.columns) != set(fields) or len(set(rel.columns.values())) != len(
            fields
        ):
            raise ValueError("missing or duplicate source columns")
        source = table(
            quoted_name(rel.name, True),
            *(column(quoted_name(rel.columns[k], True)) for k in fields),
            schema=quoted_name(self.namespace, True),
        )
        return select(source).order_by(next(iter(source.c))).limit(20001)


def engine_for(url):
    target = make_url(url)
    if target.query:
        raise ValueError("unexpected URL options")
    if target.drivername == "sqlite" and target.database and not target.host:
        path = Path(target.database).resolve(strict=True)
        if not path.is_file():
            raise ValueError("expected SQLite file")
        return create_engine(
            "sqlite://",
            creator=lambda: sqlite3.connect(path.as_uri() + "?mode=ro", uri=True),
        )
    if target.drivername != "postgresql+psycopg":
        raise ValueError("expected postgresql+psycopg or sqlite")
    args = {
        "connect_timeout": 5,
        "options": "-c statement_timeout=10000 -c lock_timeout=2000",
    }
    if target.host not in (None, "localhost", "127.0.0.1", "::1"):
        args["sslmode"] = "verify-full"
    return create_engine(target, isolation_level="REPEATABLE READ", connect_args=args)


def extract(contract, url):
    queries = [
        contract.statement("orders", ORDER_COLUMNS),
        contract.statement("refunds", REFUND_COLUMNS),
    ]
    for mapping, allowed in [
        (contract.channels, CHANNELS),
        (contract.categories, CATEGORIES),
    ]:
        if not set(mapping.values()) <= set(allowed):
            raise ValueError("unknown target dimension")
    engine = engine_for(url)
    try:
        with engine.begin() as c:
            if c.dialect.name == "postgresql":
                c.exec_driver_sql("SET TRANSACTION READ ONLY")
            else:
                c.exec_driver_sql("PRAGMA query_only=ON")
                c.exec_driver_sql("BEGIN")

            def read(stmt):
                size = 0
                for i, row in enumerate(
                    c.execution_options(stream_results=True).execute(stmt), 1
                ):
                    if i > 20000 or any(type(x) not in (int, str) for x in row):
                        raise ValueError("row limit, NULL or unsupported field type")
                    values = list(map(str, row))
                    size += sum(len(v.encode()) for v in values)
                    if size > 5_000_000:
                        raise ValueError("extract too large")
                    yield values

            def orders():
                for row in read(queries[0]):
                    for idx, mapping in (
                        (2, contract.channels),
                        (3, contract.categories),
                    ):
                        if mapping:
                            if row[idx] not in mapping:
                                raise ValueError("unmapped business value")
                            row[idx] = mapping[row[idx]]
                    yield row

            result = normalize(orders(), read(queries[1]))
            if len(result.periods) < 2:
                raise ValueError("need two periods")
            return result
    finally:
        engine.dispose()


def load_contract(path):
    config = Contract.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))
    return extract(config, os.environ["DELTA_SOURCE_URL"])
