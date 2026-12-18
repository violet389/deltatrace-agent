"""Authenticated API. Public mode serves synthetic data only."""

import hashlib
import json
import os
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from queue import Empty, Queue
from threading import BoundedSemaphore
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from agent import analyse
from ledger import Ledger, sample
from reasoner import DeepSeek
from storage import Conflict, Limits, Store


class Identity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    tenant: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,48}$")
    user: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,48}$")
    role: Literal["viewer", "analyst", "admin"]
    channel: Literal["直播间", "平台店", "自营站"] | None = None

    def owner(self):
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


class Ask(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=160)
    session: str | None = Field(default=None, pattern="^[a-f0-9]{32}$")
    version: int = Field(default=0, ge=0, le=2147483646)
    model: bool = False


def create(store=None, accounts=None, limits=None, private=None):
    private = (
        (os.getenv("DELTA_MODE", "demo") == "private") if private is None else private
    )
    if os.getenv("DELTA_MODE", "demo") not in ("demo", "private"):
        raise ValueError("Invalid mode")
    if accounts is None:
        accounts = json.loads(os.getenv("DELTA_USERS", "{}"))
    users = {k: Identity.model_validate(v) for k, v in accounts.items()}
    if private and (not users or any(len(k) < 32 or not k.isascii() for k in users)):
        raise ValueError(
            "Configure private identities with random 32+ character tokens"
        )
    if not private and users:
        raise ValueError("Set DELTA_MODE=private before loading users")
    store = store or Store(os.getenv("DELTA_DB"))
    redis_url = os.getenv("DELTA_REDIS")
    limits = limits or Limits(
        Redis.from_url(redis_url, socket_connect_timeout=2, socket_timeout=2)
        if redis_url
        else None
    )
    workers = ThreadPoolExecutor(max_workers=6)
    capacity = BoundedSemaphore(6)
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(_):
        try:
            yield
        finally:
            workers.shutdown(wait=True)
            store.db.dispose()
            if limits.redis is not None:
                limits.redis.close()

    api = FastAPI(
        lifespan=lifespan,
        title="DeltaTrace",
        version="2.1",
        openapi_url=None if private else "/openapi.json",
        docs_url=None if private else "/docs",
        redoc_url=None,
    )
    api.state.store = store

    @api.exception_handler(RequestValidationError)
    async def invalid_request(_, exc):
        return JSONResponse(
            {"detail": "请求格式错误，请检查问题、会话和版本"}, status_code=422
        )

    @api.exception_handler(SQLAlchemyError)
    async def unavailable(_, exc):
        return JSONResponse({"detail": "存储暂不可用"}, status_code=503)

    @api.middleware("http")
    async def no_cache(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    def identify(authorization: str | None = Header(default=None)):
        if not private:
            return Identity(tenant="demo", user="local", role="analyst")
        val = (authorization or "").removeprefix("Bearer ")
        if authorization and authorization.startswith("Bearer ") and val.isascii():
            for token, identity in users.items():
                if secrets.compare_digest(token, val):
                    return identity
        raise HTTPException(401, "缺少有效凭证")

    auth = Depends(identify)

    def client(identity=auth):
        try:
            if not limits.allow(identity.owner()):
                raise HTTPException(429, "请求过多，请稍后重试")
        except RedisError as e:
            raise HTTPException(503, "限流服务暂不可用") from e
        return identity

    authorized = Depends(client)

    @api.get("/health")
    def health():
        return {"status": "live", "private": private}

    @api.get("/ready")
    def ready():
        try:
            store.get("probe", "probe")
            if limits.redis is not None:
                limits.redis.ping()
        except (RedisError, SQLAlchemyError) as exc:
            raise HTTPException(503, "依赖不可用") from exc
        return {"status": "ready"}

    @api.get("/metrics")
    def metrics(user=auth):
        if private and user.role != "admin":
            raise HTTPException(403, "需要管理员权限")
        return store.metrics()

    @api.delete("/sessions/{sid}")
    def forget(sid: str, user=authorized):
        store.forget(user.owner(), sid)
        return {"status": "deleted"}

    def execute(req, user, emit=None):
        rid = secrets.token_hex(16)
        start = time.perf_counter()
        owner = user.owner()
        status = "error"
        report = {}
        remote = None
        committed = False

        def audit_args():
            return (
                rid,
                owner,
                status,
                int((time.perf_counter() - start) * 1000),
                report.get("policy", "none"),
                remote.stats if remote else {},
            )

        try:
            if req.model:
                if (
                    private
                    or os.getenv("DELTA_DEMO_MODEL") != "enabled"
                    or not os.getenv("DEEPSEEK_API_KEY")
                ):
                    raise HTTPException(403, "该服务未启用公开样例模型调用")
                remote = DeepSeek(os.environ["DEEPSEEK_API_KEY"])
            sid = req.session or secrets.token_hex(16)
            version, prior = store.get(owner, sid)
            if req.version != version or (req.session is not None and not version):
                raise Conflict()
            data, revision = (
                store.snapshot(user.tenant) if private else (sample(), "demo")
            )
            if private and version and prior.get("revision") != revision:
                raise Conflict()
            if data is None:
                raise HTTPException(503, "该租户尚未发布数据")
            if user.channel:
                orders = [r for r in data.orders if r[2] == user.channel]
                ids = {r[0] for r in orders}
                data = Ledger(orders, [r for r in data.refunds if r[0] in ids])
            report = analyse(
                req.question,
                data,
                remote,
                previous=prior,
                scope_channel=user.channel,
                emit=emit,
            )
            status = report["status"]
            if status == "forbidden":
                raise HTTPException(403, "渠道超出授权范围")
            if status == "ok":
                memory = report.pop("memory")
                if private:
                    memory["revision"] = report["revision"] = revision
                version = store.save(
                    owner,
                    sid,
                    version,
                    memory,
                    audit=audit_args(),
                    tenant=user.tenant if private else None,
                )
                committed = True
            if user.role == "viewer":
                for key in (
                    "catalog",
                    "evidence",
                    "reconciled",
                    "axes",
                    "filters",
                    "model_stats",
                ):
                    report.pop(key, None)
            report.update(
                request_id=rid, version=version, session=sid if version else None
            )
            return report
        except Conflict as exc:
            status = "conflict"
            raise HTTPException(409, "会话或数据版本已变更，请重新提问") from exc
        except SQLAlchemyError as exc:
            raise HTTPException(503, "存储暂不可用") from exc
        except HTTPException as e:
            status = str(e.status_code)
            raise
        finally:
            if not committed and status != "ok":
                try:
                    store.audit(*audit_args())
                except SQLAlchemyError as exc:
                    raise HTTPException(503, "存储暂不可用") from exc

    def enter():
        if not capacity.acquire(blocking=False):
            raise HTTPException(503, "分析队列已满")

    @api.post("/analyse")
    def ask(req: Ask, user=authorized):
        enter()
        try:
            return execute(req, user)
        finally:
            capacity.release()

    @api.post("/stream")
    def stream(req: Ask, user=authorized):
        enter()
        queue = Queue()

        def run():
            try:
                queue.put(
                    ("result", execute(req, user, lambda x: queue.put(("step", x))))
                )
            except HTTPException as e:
                queue.put(("error", {"status": e.status_code, "message": e.detail}))
            except Exception:  # noqa: BLE001 - terminate the event stream without leaking backend errors
                queue.put(("error", {"status": 500, "message": "分析未完成"}))
            finally:
                capacity.release()

        workers.submit(run)

        def events():
            while True:
                try:
                    kind, data = queue.get(timeout=5)
                except Empty:
                    yield ": heartbeat\n\n"
                    continue
                yield f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
                if kind != "step":
                    break

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    return api
