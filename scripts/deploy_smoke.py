# 部署前冒烟测试：把「上线后才会暴露」的失败提前到本机
#
#   python scripts/deploy_smoke.py --base http://127.0.0.1:8000
#   python scripts/deploy_smoke.py --base https://civil-qa.onrender.com --expect-vector 0
#
# 为什么单独写一个脚本而不是复用 pytest：
#   tests/ 里的用例全部离线（conftest 注入 CIVIL_QA_OFFLINE=1 + fake provider），
#   它们证明的是「逻辑对」，证明不了「这台机器/这个平台能跑」。现场失败的通常是
#   出网、环境变量、静态资源缺失、SSE 被反代缓冲这四类，只能用真实 HTTP 探。
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


#: 绝不允许出现在 HTTP 响应体、响应头或 Set-Cookie 之外的任何地方的值。
#: 由 --password 传入（来自环境变量），脚本只比较、不打印。
_SECRET = ""

#: 登录探测用的用户名（默认 admin，与 config 的 auth.bootstrap_user 对齐）
_USER = "admin"

#: 响应里若命中这些子串，说明服务端把内部细节回显给了客户端。
_LEAK_MARKERS = (
    "Traceback (most recent call last)",
    "password_hash",
    "scrypt$",
    "NVIDIA_API_KEY",
    "nvapi-",
    "CIVIL_QA_ADMIN_PASSWORD",
    "/app/",
    "sqlite3.OperationalError",
    "site-packages",
)

# 控制台编码是 gbk 时（Windows 默认，本仓库实测踩过）直接打印 ✓/✗ 会抛
# UnicodeEncodeError 把冒烟脚本自己搞崩，而它恰恰是现场救火的工具。
# 因此先尝试把 stdout 切成 UTF-8，切不动就退回纯 ASCII 记号。
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
except Exception:  # noqa: BLE001 老 Python 或非文本流
    pass

_UTF8 = (getattr(sys.stdout, "encoding", "") or "").lower().replace("-", "") == "utf8"
OK = "[OK]" if not _UTF8 else "✓"
BAD = "[FAIL]" if not _UTF8 else "✗"
WARN = "[WARN]" if not _UTF8 else "!"


def _color(text: str, code: str, enabled: bool) -> str:
    return f"\033[{code}m{text}\033[0m" if enabled else text

results: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str = "", warn_only: bool = False) -> None:
    results.append((name, ok, detail))
    mark = OK if ok else (WARN if warn_only else BAD)
    print(f"  {mark} {name}{('  — ' + detail) if detail else ''}", flush=True)


def get(url: str, timeout: float = 15.0) -> tuple[int, bytes, dict]:
    req = urllib.request.Request(url, headers={"User-Agent": "deploy-smoke/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers or {})
    except Exception as e:  # noqa: BLE001
        # 连接被拒 / DNS 失败 / 超时：都必须变成「一项失败」，而不是让脚本崩掉。
        # 现场最需要的恰恰是「打不通」这个结论，traceback 会把它淹没。
        raise ConnectionFailure(f"{type(e).__name__}: {e}") from e


class ConnectionFailure(RuntimeError):
    """目标不可达。调用方据此把它记为一项失败并继续跑剩下的检查。"""


def check_liveness(base: str, expect_articles: int) -> None:
    code, body, _ = get(f"{base}/api/health")
    if code != 200:
        record("GET /api/health", False, f"HTTP {code}")
        return
    d = json.loads(body)
    record("GET /api/health", True, f"version={d.get('version')} model={d.get('model')}")
    record(
        "索引已加载",
        bool(d.get("index_exists")) and (d.get("articles") or 0) >= expect_articles,
        f"articles={d.get('articles')}（期望 ≥{expect_articles}）",
    )
    # vector_active=False 不一定是故障：可能是 CIVIL_QA_VECTOR=0 或缺少 API key。
    # 这里只负责让它**可见**，判定交给调用方的 --expect-vector。
    record("vector_active", True, str(d.get("vector_active")), warn_only=not d.get("vector_active"))


def check_readiness(base: str) -> None:
    code, body, _ = get(f"{base}/api/ready")
    d = json.loads(body)
    record("/api/ready 可服务", code == 200 and bool(d.get("ok")), f"HTTP {code} degraded={d.get('degraded')}")
    reasons = d.get("retrieval_reasons") or {}
    if reasons:
        print(f"     检索层降级原因: {json.dumps(reasons, ensure_ascii=False)}", flush=True)
    checks = d.get("checks") or {}
    record("语料库可读", bool(checks.get("corpus_db")), str(checks))


def check_spa(base: str) -> None:
    code, body, _ = get(f"{base}/")
    if code != 200:
        record("SPA 首页", False, f"HTTP {code}")
        return
    record("SPA 首页", True, f"{len(body)} bytes")
    import re

    refs = re.findall(rb'(?:src|href)="(/assets/[^"]+)"', body)
    missing = []
    for ref in refs:
        c, _, _ = get(base + ref.decode())
        if c != 200:
            missing.append(f"{ref.decode()}→{c}")
    record("首页引用的静态资源", not missing, ", ".join(missing) if missing else f"{len(refs)} 个全部 200")
    # 深链必须回落到 index.html，否则刷新管理台就是 404
    c, b, _ = get(f"{base}/admin/dashboard")
    record("SPA 深链回落", c == 200 and b"<html" in b.lower(), f"HTTP {c}")


def check_stream(base: str, timeout: float) -> None:
    """SSE 必须**边算边到**，而不是算完一次性吐出。

    判据：首字节时间显著小于总时长，且至少收到 2 个 data: 帧。
    只测「能返回 200」是不够的——被反代缓冲时同样是 200，只是整段最后才到。
    """
    q = urllib.parse.quote("房东不退押金怎么办？")
    url = f"{base}/api/chat/stream?question={q}"
    req = urllib.request.Request(url, headers={"Accept": "text/event-stream"})
    t0 = time.perf_counter()
    frames = 0
    first_frame_at = None
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            code = r.status
            ctype = r.headers.get("Content-Type", "")
            while True:
                line = r.readline()
                if not line:
                    break
                if line.startswith(b"data:"):
                    frames += 1
                    if first_frame_at is None:
                        first_frame_at = time.perf_counter() - t0
                if time.perf_counter() - t0 > timeout:
                    break
    except Exception as e:  # noqa: BLE001 网络/超时统一按失败处理
        record("SSE 流式问答", False, f"{type(e).__name__}: {e}")
        return
    total = time.perf_counter() - t0
    record("SSE 返回 200", code == 200, f"Content-Type={ctype!r}")
    record("SSE 有事件帧", frames >= 2, f"{frames} 帧")
    if first_frame_at is not None:
        # 首帧远早于总时长 → 真的在流式；两者接近 → 疑似被缓冲
        streamed = first_frame_at < total * 0.8 or total < 1.0
        record(
            "SSE 未被缓冲",
            streamed,
            f"首帧 {first_frame_at:.2f}s / 总 {total:.2f}s",
            warn_only=not streamed,
        )


def check_auth(base: str) -> None:
    # 真实前缀是 /api/auth/me（app/api/auth.py:32 的 prefix="/api/auth"）。
    # 未登录返回 401 是**正常且有信息量的**：说明身份中间件真的装上了；
    # 若返回 200 则说明 auth.enabled=false，演示前要确认是不是自己关的。
    code, body, _ = get(f"{base}/api/auth/me", timeout=10)
    if code == 401:
        record("身份中间件已启用", True, "HTTP 401（未登录，符合预期）")
    elif code == 200:
        record("身份中间件已启用", True, "HTTP 200（auth 已关闭，确认这是有意为之）", warn_only=True)
    else:
        record("身份中间件已启用", False, f"HTTP {code}")


# ---------------- 身份与凭据安全 ----------------

def _no_secret(text: str) -> bool:
    """响应里不得出现明文密码或密钥。_SECRET 为空时无从比较，按通过处理。"""
    if not _SECRET:
        return True
    return _SECRET not in text


def _leaks(text: str) -> list[str]:
    return [m for m in _LEAK_MARKERS if m in text]


def check_cookie_flags(base: str) -> None:
    """登录 Cookie 必须 HttpOnly + SameSite；HTTPS 下还必须 Secure。"""
    import http.client
    from urllib.parse import urlparse

    u = urlparse(base)
    is_https = u.scheme == "https"
    if not _SECRET:
        record("Cookie 安全属性", False, "未提供 --password，无法执行登录探测")
        return

    conn_cls = http.client.HTTPSConnection if is_https else http.client.HTTPConnection
    conn = conn_cls(u.hostname, u.port, timeout=15)
    payload = json.dumps({"username": _USER, "password": _SECRET})
    try:
        conn.request(
            "POST", f"{u.path or ''}/api/auth/login", body=payload,
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        body = resp.read().decode("utf-8", "replace")
        cookies = [v for k, v in resp.getheaders() if k.lower() == "set-cookie"]
    finally:
        conn.close()

    if resp.status != 200:
        record("登录接口", False, f"HTTP {resp.status}（凭据错误或用户不存在）")
        return
    record("登录接口", True, "HTTP 200")

    record("响应体不回显密码", _no_secret(body), "包含明文密码" if not _no_secret(body) else "")

    # 只看会话 Cookie（名字里带 session/admin 的），owner cookie 也必须安全
    for raw in cookies:
        name = raw.split("=", 1)[0].strip()
        low = raw.lower()
        # 过期/删除 Cookie（max-age=0）不参与判定
        if "max-age=0" in low.replace(" ", ""):
            continue
        has_http_only = "httponly" in low
        has_samesite = "samesite=" in low
        has_secure = "secure" in low
        ok = has_http_only and has_samesite and (has_secure or not is_https)
        flags = []
        flags.append("HttpOnly" if has_http_only else "缺少HttpOnly")
        flags.append("SameSite" if has_samesite else "缺少SameSite")
        flags.append("Secure" if has_secure else ("缺少Secure" if is_https else "Secure=按HTTP省略"))
        record(f"Cookie {name} 属性", ok, " ".join(flags))

    if not cookies:
        record("登录下发 Cookie", False, "响应没有任何 Set-Cookie")


def check_login_failure(base: str) -> None:
    """错误密码必须 401，且响应体不得回显密码或内部细节。"""
    url = f"{base}/api/auth/login"
    bad = json.dumps({"username": _USER, "password": "definitely-not-the-password-" + "x" * 8})
    req = urllib.request.Request(
        url, data=bad.encode(), headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            code, body = r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        code, body = e.code, e.read().decode("utf-8", "replace")
    record("错误密码被拒绝", code in (401, 400, 429), f"HTTP {code}")
    leaked = _leaks(body)
    record("错误响应无内部细节", not leaked, ", ".join(leaked) if leaked else "")
    record(
        "错误响应不回显试错密码",
        "definitely-not-the-password" not in body,
        "响应体含试错密码" if "definitely-not-the-password" in body else "",
    )


def check_unauthorized(base: str) -> None:
    """未带 Cookie 访问受保护端点必须 401/403，而不是 200 或 500。"""
    for path in ("/api/auth/me", "/api/admin/stats", "/api/users"):
        code, body, _ = get(f"{base}{path}", timeout=10)
        text = body.decode("utf-8", "replace")
        ok = code in (401, 403, 404)
        record(f"未授权 {path}", ok, f"HTTP {code}")
        leaked = _leaks(text)
        if leaked:
            record(f"未授权响应无内部细节 {path}", False, ", ".join(leaked))


def check_secret_not_exposed(base: str) -> None:
    """全局兜底：公开端点与前端产物里都不得出现密码或密钥。"""
    targets = ["/api/health", "/api/ready", "/", "/api/config/schema"]
    hits = []
    for path in targets:
        try:
            code, body, _ = get(f"{base}{path}", timeout=10)
        except ConnectionFailure:
            continue
        text = body.decode("utf-8", "replace")
        if not _no_secret(text):
            hits.append(f"{path}(密码)")
        marked = _leaks(text)
        if marked:
            hits.append(f"{path}({','.join(marked)})")
    record("公开端点不泄漏敏感信息", not hits, "; ".join(hits) if hits else f"检查 {len(targets)} 个端点")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="部署冒烟测试（真实 HTTP，不 mock）")
    ap.add_argument("--base", required=True, help="例如 http://127.0.0.1:8000 或 https://xxx.onrender.com")
    ap.add_argument("--expect-articles", type=int, default=1200, help="期望加载的条文数下限")
    ap.add_argument("--stream-timeout", type=float, default=120.0)
    ap.add_argument("--skip-stream", action="store_true", help="只测静态与健康检查，不发真实问答")
    ap.add_argument("--skip-security", action="store_true", help="跳过登录与凭据安全探测")
    ap.add_argument("--user", default=None, help="登录探测用户名，默认取环境变量 CIVIL_QA_ADMIN_USER 或 admin")
    ap.add_argument(
        "--password",
        default=None,
        help="登录探测密码。建议改用环境变量 CIVIL_QA_ADMIN_PASSWORD，避免密钥出现在命令行/进程表/历史里",
    )
    args = ap.parse_args(argv)

    global _SECRET, _USER
    import os

    # 命令行参数会进 shell 历史与进程列表（ps aux），所以环境变量优先。
    _SECRET = args.password or os.getenv("CIVIL_QA_ADMIN_PASSWORD", "")
    _USER = args.user or os.getenv("CIVIL_QA_ADMIN_USER", "admin")
    if args.password:
        print(
            "  [!] 检测到 --password 参数：它会留在 shell 历史与进程表中。"
            "建议改用环境变量 CIVIL_QA_ADMIN_PASSWORD。",
            flush=True,
        )

    base = args.base.rstrip("/")
    print(f"\n部署冒烟：{base}\n" + "-" * 60, flush=True)
    steps = [
        ("健康检查", lambda: check_liveness(base, args.expect_articles)),
        ("就绪探针", lambda: check_readiness(base)),
        ("前端静态资源", lambda: check_spa(base)),
        ("身份中间件", lambda: check_auth(base)),
    ]
    if not args.skip_stream:
        steps.append(("SSE 流式问答", lambda: check_stream(base, args.stream_timeout)))
    if not args.skip_security:
        steps.extend([
            ("公开端点敏感信息", lambda: check_secret_not_exposed(base)),
            ("未授权访问", lambda: check_unauthorized(base)),
            ("登录失败路径", lambda: check_login_failure(base)),
            ("登录成功与 Cookie 属性", lambda: check_cookie_flags(base)),
        ])

    for label, fn in steps:
        try:
            fn()
        except ConnectionFailure as e:
            record(f"{label}（目标不可达）", False, str(e)[:160])
            # 打不通时后面的检查没有意义，也不会给出更多信息
            print("\n目标不可达，停止后续检查。", flush=True)
            break
        except Exception as e:  # noqa: BLE001 单组异常不应吞掉整份报告
            record(label, False, f"{type(e).__name__}: {e}"[:160])

    failed = [r for r in results if not r[1]]
    print("-" * 60)
    if failed:
        print(_color(f"失败 {len(failed)} 项", "31", _UTF8))
        for name, _, detail in failed:
            print(f"  - {name}: {detail}")
        return 1
    print(_color(f"全部 {len(results)} 项通过", "32", _UTF8))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
