"""Web 服务入口：挂载身份中间件、各路由与 Vue 前端。"""
from __future__ import annotations

from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from ..auth.deps import (
    ADMIN_COOKIE,
    OWNER_COOKIE,
    auth_store,
    new_owner_id,
    owner_cookie_kwargs,
    require_admin,
)
from .admin import router as admin_router
from .models import router as models_router
from .auth import router as auth_router
from .chat import router as chat_router
from .monitor import router as monitor_router
from .public import router as public_router
from .quality import router as quality_router

ROOT = Path(__file__).resolve().parent.parent.parent
DIST = ROOT / "web" / "dist"

app = FastAPI(title="民法典民事法律智能问答系统", version="0.3.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def identity_middleware(request, call_next):
    if not request.url.path.startswith("/api"):
        return await call_next(request)

    owner = request.cookies.get(OWNER_COOKIE, "")
    issued = False
    if not owner.startswith("a_"):
        owner = new_owner_id()
        issued = True

    token = request.cookies.get(ADMIN_COOKIE, "")
    user = None
    if token:
        try:
            user = auth_store().resolve_session(token)
        except Exception:  # noqa: BLE001 身份解析失败按未登录处理
            user = None

    request.state.owner_id = f"u:{user['id']}" if user else owner
    request.state.anon_owner = owner
    request.state.user = user

    response = await call_next(request)
    if issued:
        response.set_cookie(OWNER_COOKIE, owner, **owner_cookie_kwargs())
    return response


app.include_router(public_router)
app.include_router(auth_router)
app.include_router(chat_router)
app.include_router(quality_router)
app.include_router(admin_router)
app.include_router(models_router)
app.include_router(monitor_router, dependencies=[Depends(require_admin)])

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
