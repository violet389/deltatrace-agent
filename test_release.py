import json
import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError

from agent import analyse
from importer import load
from ledger import sample
from service import create
from storage import Conflict, Store
from warehouse import Contract, engine_for, extract


@pytest.fixture
def store(tmp_path):
    db = Store(
        os.getenv("DELTA_TEST_DB", "sqlite:///" + (tmp_path / "state.db").as_posix())
    )
    yield db
    db.db.dispose()


@pytest.fixture
def tenant():
    return "t_" + secrets.token_hex(8)


@pytest.fixture(
    params=["sqlite"] + (["postgres"] if os.getenv("DELTA_TEST_DB") else [])
)
def warehouse(request, tmp_path, tenant):
    url = (
        "sqlite:///" + (tmp_path / "source.db").as_posix()
        if request.param == "sqlite"
        else os.environ["DELTA_TEST_DB"]
    )
    db = create_engine(url)
    cfg = json.loads(Path("example/warehouse.json").read_text())
    cfg["namespace"] = "main" if request.param == "sqlite" else "public"
    cfg["orders"]["name"] = sales = "sales_" + tenant
    cfg["refunds"]["name"] = returns = "returns_" + tenant
    with db.begin() as c:
        c.exec_driver_sql(
            f"CREATE TABLE {sales}(sale_id INTEGER, month_id TEXT, shop TEXT, line TEXT, cents INTEGER, secret TEXT)"
        )
        c.exec_driver_sql(f"""INSERT INTO {sales} VALUES
        (1,'2026-10','live','audio',12000,'hidden'),
        (2,'2026-11','live','audio',12000,'hidden'),
        (3,'2026-10','market','keys',15000,'hidden'),
        (4,'2026-11','market','keys',15500,'hidden')""")
        c.exec_driver_sql(
            f"CREATE TABLE {returns}(return_id INTEGER,sale_id INTEGER,credit INTEGER)"
        )
        c.exec_driver_sql(f"INSERT INTO {returns} VALUES (101,2,1000),(102,2,2000)")
    yield Contract.model_validate(cfg), url, db
    with db.begin() as c:
        c.exec_driver_sql(f"DROP TABLE {sales}")
        c.exec_driver_sql(f"DROP TABLE {returns}")
    db.dispose()


def test_equivalence(warehouse):
    contract, url, _ = warehouse
    result = extract(contract, url)
    assert result == load("example")
    assert analyse("净销售额", result)["total"]["delta"] == -2500


def test_drift(warehouse):
    cfg, url, db = warehouse
    with db.begin() as c:
        c.exec_driver_sql(
            f"UPDATE {cfg.orders.name} SET shop='unmapped' WHERE sale_id=2"
        )
    with pytest.raises(ValueError, match="unmapped"):
        extract(cfg, url)


def test_contract(warehouse):
    cfg, url, _ = warehouse
    cfg.orders.columns["gross"] = "sale_id"
    with pytest.raises(ValueError, match="duplicate"):
        extract(cfg, url)
    with pytest.raises(ValidationError):
        Contract.model_validate({**cfg.model_dump(), "namespace": "broken.name"})


def test_source_readonly(warehouse):
    cfg, url, _ = warehouse
    engine = engine_for(url)
    try:
        with engine.begin() as c:
            if c.dialect.name == "sqlite":
                assert c.exec_driver_sql("PRAGMA database_list").fetchone()[2]
                with pytest.raises(SQLAlchemyError):
                    c.exec_driver_sql(
                        f"UPDATE {cfg.orders.name} SET cents=0 WHERE FALSE"
                    )
            else:
                assert c.get_isolation_level() == "REPEATABLE READ"
                c.exec_driver_sql("SET TRANSACTION READ ONLY")
                assert c.exec_driver_sql("SHOW transaction_read_only").scalar() == "on"
    finally:
        engine.dispose()


def test_repeat_publish_and_rollback(store, tenant):
    a = store.publish(tenant, load("example"))
    assert store.publish(tenant, load("example"), a) == a
    with pytest.raises(Conflict):
        store.rollback(tenant, a)
    b = store.publish(tenant, sample(), a)
    with pytest.raises(Conflict):
        store.rollback(tenant, a)
    c = store.rollback(tenant, b)
    assert len({a, b, c}) == 3
    assert analyse("净销售额", store.source(tenant))["total"]["delta"] == -2500


def test_two_publishes(store, tenant):
    a = store.publish(tenant, load("example"))

    def publish(i):
        try:
            store.publish(tenant, sample(i), a)
            return True
        except Conflict:
            return False

    with ThreadPoolExecutor(2) as p:
        assert sum(p.map(publish, [1, 2])) == 1


def client(store, tenant):
    key = secrets.token_hex(32)
    return TestClient(
        create(
            store,
            {key: {"tenant": tenant, "role": "analyst", "user": "x"}},
            private=True,
        ),
        headers={"Authorization": "Bearer " + key},
    )


def test_stale_session(store, tenant):
    store.publish(tenant, load("example"))
    with client(store, tenant) as c:
        first = c.post("/analyse", json={"question": "净销售额"}).json()
        store.publish(tenant, sample())
        follow = {"question": "那只看耳机呢", "session": first["session"], "version": 1}
        assert c.post("/analyse", json=follow).status_code == 409
        response = c.post("/analyse", json={"question": "订单量"})
        assert response.json()["revision"] != first["revision"]
        assert response.headers["cache-control"] == "no-store"
        assert c.get("/openapi.json").status_code == 404
        assert "private-text" not in c.post("/analyse", json={"private-text": 1}).text


def test_inflight_fence(store, tenant, monkeypatch):
    store.publish(tenant, load("example"))

    def switch(*args, **kwargs):
        store.publish(tenant, sample())
        return analyse(*args, **kwargs)

    monkeypatch.setattr("service.analyse", switch)
    with client(store, tenant) as c:
        assert c.post("/analyse", json={"question": "净销售额"}).status_code == 409


def test_audit_rollback(store, tenant, monkeypatch):
    store.publish(tenant, sample())
    with client(store, tenant) as c:
        first = c.post("/analyse", json={"question": "订单量"}).json()
        q = {"question": "那只看耳机呢", "session": first["session"], "version": 1}
        with monkeypatch.context() as patch:

            def fail(*a, **kw):
                raise SQLAlchemyError("hidden")

            patch.setattr(store, "audit", fail)
            res = c.post("/analyse", json=q)
            assert res.status_code == 503 and "hidden" not in res.text
        assert c.post("/analyse", json=q).json()["version"] == 2
