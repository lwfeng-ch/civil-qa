"""FastAPI 依赖：匿名 owner 与管理员身份。

身份由 server.py 的中间件写入 request.state，依赖只做读取与校验，
工具/路由内部不信任任何外部传入的身份参数。
"""
from __future__ import annotations

import hashlib
import os
import secrets
import threading
import time
from pathlib import Path

from fastapi import HTTPException, Request

from ..config import load_config
from .store import AuthStore

OWNER_COOKIE = "civilqa_owner"
ADMIN_COOKIE = "civilqa_admin"
OWNER_MAX_AGE = 31536000

_store: AuthStore | None = None
_lock = threading.Lock()
_login_fails: dict[str, list[float]] = {}
_fail_lock = threading.Lock()


def auth_store() -> AuthStore:
    global _store
    if _store is not None:
        return _store
    with _lock:
        if _store is not None:
            return _store
        cfg = load_config()
        path = Path(cfg.auth.db_path)
        if not path.is_absolute():
            path = Path(__file__).resolve().parent.parent.parent / path
        store = AuthStore(path)
        user = cfg.auth.bootstrap_user or "admin"
        pwd = cfg.auth.bootstrap_password
        generated = not pwd
        if generated:
            pwd = secrets.token_urlsafe(12)
        store.ensure_bootstrap(user, pwd)
        if generated and store.count_users() == 1:
            out = path.parent / "bootstrap_admin.txt"
            out.write_text(f"{user}\n{pwd}\n", encoding="utf-8")
            try:
                os.chmod(out, 0o600)
            except OSError:
                pass
            print(f"[auth] 已生成管理员初始凭证：{user} / {pwd}（同时写入 {out}）", flush=True)
        _store = store
        return _store


def reset_auth_store() -> None:
    """仅测试使用。"""
    global _store
    with _lock:
        _store = None


def new_owner_id() -> str:
    return "a_" + secrets.token_hex(16)


def owner_cookie_kwargs() -> dict:
    return {"max_age": OWNER_MAX_AGE, "httponly": True, "samesite": "lax", "path": "/"}


def admin_cookie_kwargs(ttl_s: int) -> dict:
    return {"max_age": ttl_s, "httponly": True, "samesite": "lax", "path": "/"}


def require_owner(request: Request) -> str:
    owner = getattr(request.state, "owner_id", "")
    if not owner:
        raise HTTPException(401, "身份未初始化")
    return owner


def require_admin(request: Request) -> dict:
    user = getattr(request.state, "user", None)
    if not user:
        _audit_denied(request, "未登录")
        raise HTTPException(401, "未登录或登录已过期")
    if user.get("role") != "admin":
        _audit_denied(request, "无权限")
        raise HTTPException(403, "无权限")
    return user


def _audit_denied(request: Request, reason: str) -> None:
    from ..api.runtime import note_denied

    ip = request.client.host if request.client else "unknown"
    if not note_denied(f"{ip}:{request.url.path}"):
        return
    user = getattr(request.state, "user", None)
    auth_store().audit(
        "access.denied",
        actor=f"u:{user['id']}" if user else getattr(request.state, "owner_id", "anon"),
        role=user.get("role", "anon") if user else "anon",
        target=request.url.path,
        after=reason,
        ip=ip,
        result="denied",
    )


def login_guard(ip: str) -> None:
    """同一 IP 5 分钟内失败 5 次，第 6 次起拒绝。"""
    now = time.time()
    with _fail_lock:
        bucket = [t for t in _login_fails.get(ip, []) if now - t < 300]
        if len(bucket) >= 5:
            _login_fails[ip] = bucket
            raise HTTPException(429, "登录失败次数过多，请 5 分钟后再试")
        _login_fails[ip] = bucket


def login_failed(ip: str) -> None:
    with _fail_lock:
        _login_fails.setdefault(ip, []).append(time.time())


def login_succeeded(ip: str) -> None:
    with _fail_lock:
        _login_fails.pop(ip, None)


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
