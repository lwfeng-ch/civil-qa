"""Web 服务入口：挂载管理接口与 Vue 前端。

开发时前端跑 vite dev server（5173），通过 CORS 访问本服务；
生产时 `npm run build` 产出 web/dist，由本服务直接托管。
"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .admin import router

ROOT = Path(__file__).resolve().parent.parent.parent
DIST = ROOT / "web" / "dist"

app = FastAPI(title="民法典民事法律智能问答系统", version="0.2.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router)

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
