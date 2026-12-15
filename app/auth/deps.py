"""FastAPI 依赖：匿名 owner、管理员身份、权限点判定。

身份由 server.py 的中间件写入 request.state，依赖只做读取与校验，
工具/路由内部不信任任何外部传入的身份参数。

两层判定为什么并存
------------------
`require_admin` 是改造前就有的粗粒度判定（`role == "admin"`），既有 40+ 个端点与
测试都依赖它，语义必须一字不改。`require_permission("x")` 是本轮新增的细粒度判定：
它查角色的权限点集合，于是 auditor 这类非 admin 角色也能拿到「只读追溯」的能力。
两者**不是替代关系**——`admin` 角色的权限点是全量，所以 admin 在两个入口下行为等价。
"""
from __future__ import annotations

import hashlib
import logging
import os
import secrets
import threading
import time
from pathlib import Path

from fastapi import HTTPException, Request

from ..config import load_config
from . import rbac
from .store import AuthStore

OWNER_COOKIE = "civilqa_owner"
ADMIN_COOKIE = "civilqa_admin"
OWNER_MAX_AGE = 31536000

_log = logging.getLogger(__name__)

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
        # 必须在 ensure_bootstrap **之前**取：它只 INSERT OR IGNORE，
        # 老库已有 admin 时是 no-op，此时 count_users() 仍是老值。
        before = store.count_users()
        store.ensure_bootstrap(user, pwd)
        created = store.count_users() > before
        # 只有「这次真的建出了引导管理员」才落盘凭证。
        #
        # 曾经的判据是 `generated and store.count_users() == 1`，被实测证伪（D-17）：
        # 老库已有 admin 时 ensure_bootstrap 是 no-op，但 count_users()==1 成立，
        # 于是把一个**从未入库的随机密码**写进 bootstrap_admin.txt。运维照文件登录
        # 必然失败，现象像「密码被悄悄改了」，排查方向会被完全带偏。
        if generated and created:
            out = path.parent / "bootstrap_admin.txt"
            out.write_text(f"{user}\n{pwd}\n", encoding="utf-8")
            try:
                os.chmod(out, 0o600)
            except OSError:
                pass
            # 绝不把密码打进 stdout：容器/平台的 stdout 会进运行日志，
            # Render/Vercel 这类托管平台默认把日志保留并可被拥有者、协作者、
            # 乃至接入的日志转发服务读到（2026-12-15 部署复核）。
            # 凭证唯一出口是这个 0600 文件；容器里落盘即随实例销毁，
            # 因此线上部署必须改用 CIVIL_QA_ADMIN_PASSWORD 注入固定密码。
            print(
                f"[auth] 已生成引导管理员 {user} 的初始凭证，写入 {out}（0600）。"
                "密码不会出现在日志中；线上部署请用 CIVIL_QA_ADMIN_PASSWORD 注入。",
                flush=True,
            )
        elif generated:
            # 没建新用户就不要留一份可能过期的凭证文件：它只会误导。
            stale = path.parent / "bootstrap_admin.txt"
            if stale.exists():
                try:
                    stale.unlink()
                    print(f"[auth] 已删除过期的引导凭证文件 {stale}（其中密码从未入库）", flush=True)
                except OSError:
                    pass
        _store = store
        return _store


def reset_auth_store() -> None:
    """仅测试使用。"""
    global _store
    with _lock:
        _store = None


def new_owner_id() -> str:
    return "a_" + secrets.token_hex(16)


def _cookie_secure() -> bool:
    """HTTPS 部署时必须给 Cookie 加 Secure。

    为什么做成开关而不是恒为 True：本地开发跑的是 http://127.0.0.1，
    带 Secure 的 Cookie 会被浏览器直接丢弃，登录在开发环境当场失效——
    那会逼着人把这一行删掉，最后连线上也没了。默认 False 保持既有行为
    （AGENTS.md §6.3「默认关、关掉时逐位等于改动前」），线上用
    CIVIL_QA_COOKIE_SECURE=1 / config 的 auth.cookie_secure 打开。
    """
    try:
        return bool(load_config().auth.cookie_secure)
    except Exception:  # noqa: BLE001 配置不可读时按最保守的「不加 Secure」
        return False


def owner_cookie_kwargs() -> dict:
    return {
        "max_age": OWNER_MAX_AGE,
        "httponly": True,
        "samesite": "lax",
        "secure": _cookie_secure(),
        "path": "/",
    }


def admin_cookie_kwargs(ttl_s: int) -> dict:
    return {
        "max_age": ttl_s,
        "httponly": True,
        "samesite": "lax",
        "secure": _cookie_secure(),
        "path": "/",
    }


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


def permissions_of(user: dict | None) -> frozenset[str]:
    """用户的权限点集合。未知角色返回空集。

    刻意**不做进程内缓存**：授权变更必须立即生效，而一次权限查询是一条走主键索引的
    SQLite 读（`role_permissions` 有 `role` 索引），代价远低于一次检索。
    「改完权限要重启才生效」是运维事故的常见来源，不值得为省一次本地读而引入它。
    """
    if not user:
        return frozenset()
    role = user.get("role") or ""
    if not role:
        return frozenset()
    try:
        return auth_store().role_permissions(role)
    except Exception:  # noqa: BLE001 身份库异常按无权限处理，不把 500 抛给前端
        _log.warning("读取角色权限失败：role=%s", role, exc_info=True)
        return frozenset()


def require_permission(permission: str):
    """构造一个「要求指定权限点」的 FastAPI 依赖。

    写法是 `Depends(require_permission("admin.users"))`。返回的依赖同时检查登录态，
    所以不需要再叠 `require_admin`；叠了也不冲突（admin 恒有全部权限点）。

    错误码走 `X-Error-Code` 头（见 app/api/errors.py），让前端能区分
    「没登录」与「登录了但没这个权限」，而不是只看 401/403 猜。
    """

    def _dep(request: Request) -> dict:
        user = getattr(request.state, "user", None)
        if not user:
            _audit_denied(request, "未登录")
            raise HTTPException(
                401, "未登录或登录已过期", headers={"X-Error-Code": "auth.required"}
            )
        if permission not in permissions_of(user):
            _audit_denied(request, f"缺少权限点 {permission}", permission=permission)
            raise HTTPException(
                403, "无权限", headers={"X-Error-Code": "auth.forbidden"}
            )
        return user

    _dep.__name__ = f"require_permission_{permission.replace('.', '_')}"
    _dep.__doc__ = f"要求权限点 {permission}"
    return _dep


def _audit_denied(request: Request, reason: str, permission: str = "") -> None:
    from ..api.runtime import note_denied

    ip = request.client.host if request.client else "unknown"
    key = f"{ip}:{request.url.path}:{permission}"
    if not note_denied(key):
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


def validate_password(password: str, min_len: int = 8) -> str | None:
    """密码策略。返回错误文案（None 表示通过）。

    只做**可解释、可预期**的三条：非空、够长、不是纯重复字符。
    刻意不做「必须含大小写+数字+符号」：那类规则的实际效果是把密码推向
    `Password1!` 这种可预测形态，而且会让答辩现场的演示账号记不住。
    """
    if not password:
        return "密码不能为空"
    if len(password) < min_len:
        return f"密码至少 {min_len} 位"
    if len(set(password)) == 1:
        return "密码不能是单一重复字符"
    return None


_USERNAME_RE = __import__("re").compile(r"^[A-Za-z][A-Za-z0-9_.-]{2,31}$")


def validate_username(username: str) -> str | None:
    """用户名策略：字母开头，3–32 位，允许字母数字与 `_.-`。

    不允许中文/空格是刻意的：用户名会出现在审计 `actor` 字段与运维命令行里，
    空格会让「精确匹配 actor」这类查询产生歧义。
    """
    if not username:
        return "用户名不能为空"
    if not _USERNAME_RE.match(username):
        return "用户名需字母开头，3–32 位，仅允许字母、数字与 _ . -"
    return None


def me_payload(user: dict) -> dict:
    """`/auth/me` 与登录响应的统一用户视图：身份 + 权限点 + 菜单。

    菜单在后端计算（`rbac.build_menus`），前端直接渲染——只有后端知道当前用户
    有哪个权限点，「看得见但点进去 403」在运维体验上是明确缺陷。
    """
    perms = permissions_of(user)
    uid = user.get("id")
    display_name = str(user.get("display_name") or "")
    if not display_name and isinstance(uid, int):
        try:
            row = auth_store().get_user(uid)
            display_name = str((row or {}).get("display_name") or "")
        except Exception:  # noqa: BLE001 显示名取不到不影响鉴权
            display_name = ""
    return {
        "id": uid,
        "username": user.get("username"),
        "role": user.get("role"),
        "display_name": display_name,
        "permissions": sorted(perms),
        "menus": rbac.build_menus(perms),
    }
