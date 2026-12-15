"""Web 服务入口：挂载身份中间件、各路由与 Vue 前端。"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from ..auth.deps import (
    ADMIN_COOKIE,
    OWNER_COOKIE,
    auth_store,
    new_owner_id,
    owner_cookie_kwargs,
)
from . import errors as _errors
from .admin import router as admin_router
from .audit import router as audit_router
from .auth import router as auth_router
from .chat import router as chat_router
from .configmeta import router as configmeta_router
from .models import router as models_router
from .monitor import router as monitor_router
from .public import router as public_router
from .quality import router as quality_router
from .roles import router as roles_router
from .users import router as users_router

ROOT = Path(__file__).resolve().parent.parent.parent
DIST = ROOT / "web" / "dist"

app = FastAPI(title="民法典民事法律智能问答系统", version="0.3.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"],
)

# 异常处理器必须在 include_router 之前装：路由注册时不会捕获处理器，但
# 首次请求才装配会与「注册顺序」无关——提前装是让意图明确，不是技术必需。
_errors.install(app)


@app.middleware("http")
async def identity_middleware(request, call_next):
    # 先派发 request_id：后续任何分支（含 401/403/500）都要能带回去，
    # 所以它必须在最外层、且在任何可能抛错的逻辑之前。
    rid = _errors.new_request_id(request.headers.get("X-Request-ID"))
    request.state.request_id = rid

    if not request.url.path.startswith("/api"):
        response = await call_next(request)
        response.headers[_errors.REQUEST_ID_HEADER] = rid
        return response

    owner = request.cookies.get(OWNER_COOKIE, "")
    issued = False
    if not owner.startswith("a_"):
        owner = new_owner_id()
        issued = True

    token = request.cookies.get(ADMIN_COOKIE, "")
    user = None
    if token:
        try:
            cfg = _auth_cfg()
            user = auth_store().resolve_session_with_idle(
                token, idle_timeout_s=int(getattr(cfg, "session_idle_timeout_s", 0))
            )
        except Exception:  # noqa: BLE001 身份解析失败按未登录处理
            user = None

    request.state.owner_id = f"u:{user['id']}" if user else owner
    request.state.anon_owner = owner
    request.state.user = user
    request.state.session_key = (user or {}).get("session_key", "")

    response = await call_next(request)
    if issued:
        response.set_cookie(OWNER_COOKIE, owner, **owner_cookie_kwargs())
    response.headers[_errors.REQUEST_ID_HEADER] = rid
    return response


def _auth_cfg():
    from .runtime import cfg as _cfg

    return _cfg().auth


app.include_router(public_router)
app.include_router(auth_router)
app.include_router(chat_router)
app.include_router(quality_router)
app.include_router(admin_router)
app.include_router(models_router)
app.include_router(users_router)
app.include_router(roles_router)
app.include_router(audit_router)
app.include_router(configmeta_router)
# monitor 路由自带 require_permission("monitor.read"/"monitor.admin")，
# 不再挂 router 级 require_admin：那会让 auditor 角色用不了监控平台。
app.include_router(monitor_router)

if (DIST / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(DIST / "assets")), name="assets")


@app.get("/{full_path:path}")
def spa(full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(404, "not found")
    target = DIST / full_path
    if full_path and target.is_file():
        return FileResponse(target)
    index = DIST / "index.html"
    if not index.exists():
        raise HTTPException(503, "前端未构建：请在 web/ 下执行 npm install && npm run build")
    return FileResponse(index)
