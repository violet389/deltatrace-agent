"""Transactional state, scoped memory and audit metadata; no transcripts or SQL results stored."""

import hashlib
import json
import re
import secrets
import threading
import time
from contextlib import nullcontext
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool

from ledger import Ledger


class Conflict(Exception):
    pass


class Store:
    def __init__(self, url=None, ttl=86400):
        if not url:
            Path("local").mkdir(exist_ok=True)
            url = "sqlite:///local/sessions.db"
        self.ttl = ttl
        self.db = create_engine(
            url,
            pool_pre_ping=True,
            **(
                {"poolclass": StaticPool, "connect_args": {"check_same_thread": False}}
                if url == "sqlite://"
                else {
                    "pool_size": 5,
                    "max_overflow": 3,
                    "pool_timeout": 5,
                    "connect_args": {
                        "connect_timeout": 5,
                        "options": "-c statement_timeout=5000 -c lock_timeout=3000",
                    },
                }
                if url.startswith("postgresql")
                else {}
            ),
        )
        with self.db.begin() as c:
            for stmt in (
                "CREATE TABLE IF NOT EXISTS dt_sessions(owner_key TEXT, sid TEXT, version INTEGER, expires BIGINT, state TEXT, PRIMARY KEY(owner_key,sid))",
                "CREATE TABLE IF NOT EXISTS dt_events(rid TEXT PRIMARY KEY, actor TEXT, created BIGINT, status TEXT, elapsed INTEGER, tokens INTEGER, calls INTEGER, policy TEXT)",
                "CREATE INDEX IF NOT EXISTS dt_time ON dt_events(created)",
                "CREATE TABLE IF NOT EXISTS dt_sources(tenant TEXT PRIMARY KEY, snapshot TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS dt_versions(tenant TEXT PRIMARY KEY, revision TEXT NOT NULL, previous TEXT, changed BIGINT NOT NULL)",
            ):
                c.execute(text(stmt))
            c.execute(
                text("""INSERT INTO dt_versions(tenant,revision,changed)
              SELECT tenant,'legacy',0 FROM dt_sources WHERE TRUE ON CONFLICT(tenant) DO NOTHING""")
            )

    def publish(self, tenant, data, expected=None):
        if (
            data.public
            or not data.orders
            or len(data.orders) > 20000
            or len(data.refunds) > 20000
        ):
            raise ValueError("expected a validated local extract")
        return self._switch(
            tenant, json.dumps(vars(data), ensure_ascii=False), expected
        )

    def rollback(self, tenant, expected):
        if not expected:
            raise ValueError("current revision required")
        return self._switch(tenant, None, expected)

    def _switch(self, tenant, candidate, expected):
        """Keep one previous snapshot. Even a rollback issues a fresh session fence."""
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", tenant):
            raise ValueError("invalid tenant")
        params = {"t": tenant, "now": int(time.time())}
        with self.db.begin() as c:
            c.execute(
                text(
                    "INSERT INTO dt_versions(tenant,revision,changed) VALUES(:t,'legacy',:now) ON CONFLICT(tenant) DO NOTHING"
                ),
                params,
            )
            lock = " FOR UPDATE" if c.dialect.name == "postgresql" else ""
            current, previous = c.execute(
                text(
                    "SELECT revision,previous FROM dt_versions WHERE tenant=:t" + lock
                ),
                params,
            ).one()
            if expected is not None and expected != current:
                raise Conflict("snapshot changed")
            old = c.execute(
                text("SELECT snapshot FROM dt_sources WHERE tenant=:t"), params
            ).scalar()
            if candidate is None:
                if previous is None:
                    raise Conflict("no rollback snapshot")
                candidate = previous
            if candidate == old and current != "legacy":
                return current
            revision = secrets.token_hex(16)
            params.update(old=old, rev=revision, s=candidate)
            c.execute(
                text(
                    "UPDATE dt_versions SET previous=:old,revision=:rev,changed=:now WHERE tenant=:t"
                ),
                params,
            )
            c.execute(
                text("""INSERT INTO dt_sources(tenant,snapshot) VALUES(:t,:s)
                ON CONFLICT(tenant) DO UPDATE SET snapshot=excluded.snapshot"""),
                params,
            )
            return revision

    def snapshot(self, tenant):
        with self.db.connect() as c:
            row = c.execute(
                text("""SELECT snapshot,COALESCE(revision,'legacy') FROM dt_sources
                LEFT JOIN dt_versions USING(tenant) WHERE tenant=:t"""),
                {"t": tenant},
            ).first()
        return (Ledger(**json.loads(row[0])), row[1]) if row else (None, None)

    def source(self, tenant):
        return self.snapshot(tenant)[0]

    def get(self, owner, sid):
        with self.db.connect() as c:
            row = c.execute(
                text(
                    "SELECT version,state FROM dt_sessions WHERE owner_key=:o AND sid=:s AND expires>:t"
                ),
                {"o": owner, "s": sid, "t": int(time.time())},
            ).first()
        return (row[0], json.loads(row[1])) if row else (0, None)

    def save(self, owner, sid, version, state, *, audit=None, tenant=None):
        now = int(time.time())
        values = {
            "o": owner,
            "s": sid,
            "v": version,
            "data": json.dumps(state, ensure_ascii=False),
            "t": now,
            "exp": now + self.ttl,
        }
        try:
            with self.db.begin() as c:
                if version == 0:
                    c.execute(
                        text(
                            "DELETE FROM dt_sessions WHERE owner_key=:o AND sid=:s AND expires<=:t"
                        ),
                        values,
                    )
                    c.execute(
                        text("INSERT INTO dt_sessions VALUES(:o,:s,1,:exp,:data)"),
                        values,
                    )
                else:
                    result = c.execute(
                        text("""UPDATE dt_sessions SET version=version+1,expires=:exp,state=:data
                      WHERE owner_key=:o AND sid=:s AND version=:v AND expires>:t"""),
                        values,
                    )
                    if result.rowcount != 1:
                        raise Conflict()
                if tenant is not None:
                    lock = " FOR SHARE" if c.dialect.name == "postgresql" else ""
                    active = c.execute(
                        text("SELECT revision FROM dt_versions WHERE tenant=:t" + lock),
                        {"t": tenant},
                    ).scalar()
                    if (active or "legacy") != state.get("revision"):
                        raise Conflict("snapshot changed")
                if audit:
                    self.audit(*audit, connection=c)
        except IntegrityError as e:
            raise Conflict() from e
        return version + 1

    def forget(self, owner, sid):
        with self.db.begin() as c:
            c.execute(
                text("DELETE FROM dt_sessions WHERE owner_key=:o AND sid=:s"),
                {"o": owner, "s": sid},
            )

    def audit(self, rid, actor, status, elapsed, policy, usage, *, connection=None):
        now = int(time.time())
        with self.db.begin() if connection is None else nullcontext(connection) as c:
            c.execute(
                text("INSERT INTO dt_events VALUES(:id,:a,:t,:st,:e,:n,:q,:p)"),
                {
                    "id": rid,
                    "a": hashlib.sha256(actor.encode()).hexdigest()[:20],
                    "t": now,
                    "st": status,
                    "e": elapsed,
                    "n": usage.get("input_tokens", 0) + usage.get("output_tokens", 0),
                    "q": usage.get("requests", 0),
                    "p": policy,
                },
            )
            if int(rid[:2], 16) < 4:
                c.execute(
                    text("DELETE FROM dt_events WHERE created<:t"),
                    {"t": now - 30 * 86400},
                )
                c.execute(text("DELETE FROM dt_sessions WHERE expires<=:t"), {"t": now})

    def metrics(self):
        with self.db.connect() as c:
            rows = c.execute(
                text(
                    "SELECT status,elapsed,tokens,calls,policy FROM dt_events ORDER BY created DESC,rid DESC LIMIT 500"
                )
            ).all()
        from collections import Counter
        from math import ceil

        return {
            "window": len(rows),
            "status": dict(Counter(x[0] for x in rows)),
            "p95_ms": sorted(x[1] for x in rows)[ceil(0.95 * len(rows)) - 1]
            if rows
            else None,
            "model_tokens": sum(x[2] for x in rows),
            "model_requests": sum(x[3] for x in rows),
            "policies": dict(Counter(x[4] for x in rows)),
        }


class Limits:
    def __init__(self, redis=None, quota=60):
        self.redis = redis
        self.quota = quota
        self.lock = threading.Lock()
        self.counts = {}
        self.minute = 0

    def allow(self, owner):
        key = hashlib.sha256(owner.encode()).hexdigest()
        minute = int(time.time()) // 60
        if self.redis is not None:
            pipe = self.redis.pipeline(transaction=True)
            name = f"delta:quota:{key}:{minute}"
            n, _ = pipe.incr(name).expire(name, 120).execute()
            return n <= self.quota
        with self.lock:
            if self.minute != minute:
                self.counts.clear()
                self.minute = minute
            self.counts[key] = self.counts.get(key, 0) + 1
            return self.counts[key] <= self.quota
