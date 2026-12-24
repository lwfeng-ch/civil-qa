"""Private evaluation workbench. The older, built-in SSE run stays in admin.py."""

from __future__ import annotations

import copy
import json
import sqlite3
import threading
from contextlib import asynccontextmanager
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from .. import eval_analysis as analysis
from .. import eval_import as datasets
from .. import eval_report
from ..auth import keystore
from ..auth.deps import auth_store, permissions_of, require_permission
from ..eval_store import ACTIVE, Problem, conflict, encode, run_view
from ..eval_worker import EVAL_LOCK, MODES, Workbench
from . import models, runtime

_instance = None
_lifetime = threading.Lock()


def service():
    global _instance
    with _lifetime:
        if _instance is None:
            _instance = Workbench()
        return _instance


def shutdown():
    global _instance
    with _lifetime:
        if _instance is not None:
            _instance.shutdown()
            _instance = None


@asynccontextmanager
async def lifespan(app):
    try:
        yield
    finally:
        await run_in_threadpool(shutdown)


class PrivateRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def guarded(request):
            try:
                result = await handle(request)
                result.headers["Cache-Control"] = "no-store"
                return result
            except Problem as e:
                raise HTTPException(e.status, e.detail, headers={"Cache-Control": "no-store"}) from None
            except RequestValidationError:
                raise HTTPException(422, dict(code="invalid_input", message="请检查请求参数")) from None
            except (OSError, sqlite3.Error, keystore.KeyStoreError):
                raise HTTPException(503, dict(code="unavailable", message="评测存储或密钥库暂不可用")) from None

        return guarded


router = APIRouter(
    prefix="/api/eval",
    tags=["evaluation"],
    route_class=PrivateRoute,
    dependencies=[Depends(require_permission("admin.eval"))],
)


def owner(request: Request):
    return int(request.state.user["id"])


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Start(Input):
    set_id: str
    version: str
    mode: str = MODES[0]
    request_id: UUID


class Control(Input):
    attempt: int = Field(ge=1, strict=True)


@router.get("/sets/template")
def template():
    return Response(
        datasets.template(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="eval-template.csv"'},
    )


async def upload(request):
    size = request.headers.get("content-length", "0")
    if not size.isdigit() or len(size) > 12 or int(size) > datasets.MAX_BYTES:
        datasets.reject("文件不能超过 5 MB", 413)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > datasets.MAX_BYTES:
            datasets.reject("文件不能超过 5 MB", 413)
        body.extend(chunk)
    return bytes(body)


@router.post("/sets/preview")
async def preview(request: Request, filename: str = Query(max_length=255)):
    return await run_in_threadpool(datasets.preview, owner(request), filename, await upload(request))


@router.post("/sets", status_code=201)
async def create(request: Request, filename: str = Query(max_length=255)):
    uid = owner(request)
    items = await run_in_threadpool(
        datasets.confirm, uid, filename, await upload(request), request.headers.get("X-Eval-Preview", "")
    )
    return await run_in_threadpool(lambda: service().store.create_set(uid, datasets.safe_name(filename), items))


@router.get("/sets")
def sets(request: Request, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
    items = service().store.sets(owner(request))
    return dict(items=items[offset : offset + limit], total=len(items))


@router.get("/sets/{set_id}")
def dataset(request: Request, set_id: str, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
    store = service().store
    with store.db() as c:
        meta, items = store.dataset(c, owner(request), set_id)
    return dict(set=meta, items=items[offset : offset + limit], total=len(items))


@router.delete("/sets/{set_id}")
def remove(request: Request, set_id: str):
    service().store.remove(owner(request), set_id)
    return {"removed": True}


@router.get("/runs")
def runs(request: Request, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
    uid = owner(request)
    work = service()
    work.recover()
    with work.store.db() as c:
        c.execute("BEGIN")
        total = c.execute("SELECT count(*) FROM eval_runs WHERE creator_id=?", (uid,)).fetchone()[0]
        active = c.execute(
            "SELECT id FROM eval_runs WHERE creator_id=? AND status IN ('running','stopping')", (uid,)
        ).fetchone()
        rows = c.execute(
            "SELECT * FROM eval_runs WHERE creator_id=? ORDER BY started_at DESC,id DESC LIMIT ? OFFSET ?",
            (uid, limit, offset),
        )
        return dict(
            items=[run_view(row) for row in rows],
            total=total,
            busy=EVAL_LOCK.locked(),
            active_id=active[0] if active else None,
        )


@router.post("/runs", status_code=202)
def start(request: Request, body: Start, response: Response):
    run, created = service().start(owner(request), body.set_id, body.version, body.mode, str(body.request_id))
    if not created:
        response.status_code = 200
    return run


@router.get("/runs/{run_id}")
def snapshot(request: Request, run_id: str, after: int = 0):
    work = service()
    work.recover()
    return work.store.snapshot(owner(request), run_id, after)


@router.post("/runs/{run_id}/stop", status_code=202)
def stop(request: Request, run_id: str, body: Control):
    return service().stop(owner(request), run_id, body.attempt)


@router.post("/runs/{run_id}/resume", status_code=202)
def resume(request: Request, run_id: str, body: Control):
    return service().resume(owner(request), run_id, body.attempt)


@router.get("/runs/{run_id}/rows/{position}")
def row_detail(request: Request, run_id: str, position: int):
    return eval_report.detail(service().store, owner(request), run_id, position)


def _event(name, data, position=None):
    prefix = f"id: {position}\n" if position else ""
    return f"{prefix}event: {name}\ndata: {encode(data)}\n\n"


@router.get("/runs/{run_id}/events")
def events(request: Request, run_id: str, after: int = 0):
    uid = owner(request)
    work = service()
    header = request.headers.get("last-event-id")
    if header and (not header.isdigit() or len(header) > 6):
        raise Problem(400, "cursor", "题序无效")
    cursor = int(header) if header else after
    initial = work.store.snapshot(uid, run_id, cursor)

    def stream():
        nonlocal cursor
        data = initial
        while not work.closing.is_set():
            run = data["run"]
            yield _event("state", {"run": run})
            for item in data["rows"]:
                cursor = item["position"]
                summary = (
                    data["summary"]
                    if cursor == run["done"]
                    else eval_report.detail(work.store, uid, run_id, cursor)["prefix"]
                )
                yield _event("row", dict(run_id=run_id, attempt=run["attempt"], row=item, summary=summary), cursor)
            if run["status"] not in ACTIVE:
                yield _event("end", dict(run=run, summary=data["summary"]))
                return
            with work.changed:
                current = work.store.run(uid, run_id)
                if (
                    current["done"] == cursor
                    and current["status"] == run["status"]
                    and current["current_position"] == (run["current"] or {}).get("position")
                ):
                    work.changed.wait(2)
            yield ": ping\n\n"
            if "admin.eval" not in permissions_of(request.state.user):
                return
            work.recover()
            data = work.store.snapshot(uid, run_id, cursor)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})


@router.get("/runs/{run_id}/report")
def report(request: Request, run_id: str, variant: Literal["base", "full"] = "full"):
    return service().store.report(owner(request), run_id, variant)


@router.get("/runs/{run_id}/download")
def download(
    request: Request, run_id: str, format: Literal["json", "md"] = "md", variant: Literal["base", "full"] = "full"
):
    store = service().store
    uid = owner(request)
    if format == "md":
        text = store.report(uid, run_id, variant)["markdown"]
        media = "text/markdown"
    else:
        with store.db() as c:
            c.execute("BEGIN")
            run = store.owned(c, uid, run_id)
            text = encode(
                dict(summary=json.loads(run["summary_json"]), rows=[row for row, _ in store.records(c, run_id)])
            )
        media = "application/json"
    return Response(
        text,
        media_type=media,
        headers={
            "Content-Disposition": f'attachment; filename="eval-{UUID(run_id)}.{format}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


def _config():
    with runtime.config_lock():
        return copy.deepcopy(runtime.cfg())


def _resolve(request, selection, test=False):
    if not isinstance(selection, dict):
        raise analysis.issue()
    source = selection.get("source")
    if test or source != "service":
        require_permission("admin.models")(request)
    store = None
    if source == "personal":
        models._user_id(request)
        store = models._key_store()
    return analysis.resolve(selection, owner(request), _config(), store)


@router.get("/analysis/options")
def options(request: Request):
    user = request.state.user
    manage = "admin.models" in permissions_of(user)
    access = manage and user.get("role") == "admin"
    if access:
        models._user_id(request)
    store = models._key_store() if access and keystore.available() else None
    return analysis.options(_config(), owner(request), manage, access, store)


@router.post("/analysis/test")
def probe(request: Request, body: dict):
    target = _resolve(request, body, True)
    analysis.invoke(target, "请只回答 OK")
    return dict(ok=True, model=target["model"])


@router.post("/analysis/keys")
def save_key(request: Request, body: dict):
    require_permission("admin.models")(request)
    uid = models._user_id(request)
    if not isinstance(body.get("selection"), dict) or set(body) - {"selection", "confirm_replace", "expected_version"}:
        raise analysis.issue()
    result = analysis.save_key(models._key_store(), uid, body, _config())
    auth_store().audit(
        "config.user_key.upsert",
        actor=f"u:{uid}",
        role=request.state.user["role"],
        target=f"{result['provider']}/{result['model']}",
        after="key_set=true",
        ip=request.client.host if request.client else "",
        result="ok",
    )
    return result


@router.post("/runs/{run_id}/analysis")
def analyze(request: Request, run_id: str, body: dict):
    work = service()
    uid = owner(request)
    r = work.store.run(uid, run_id)
    if not r["report_md"]:
        raise conflict("报告尚未就绪", "not_ready")
    if set(body) != {"selection"}:
        raise analysis.issue()
    with work.control:
        if run_id in work.analyzing:
            raise conflict("正在分析该批次", "busy")
        work.analyzing.add(run_id)
    try:
        target = _resolve(request, body["selection"])
        with work.store.db() as c:
            rows = [row for row, _ in work.store.records(c, run_id)]
        result = analysis.analyze(target, json.loads(r["summary_json"]), rows)
        work.store.publish_report(uid, run_id, r["report_md"], result)
        return result
    finally:
        with work.control:
            work.analyzing.discard(run_id)
