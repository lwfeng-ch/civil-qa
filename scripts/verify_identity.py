"""实机验证：对已启动的真实 HTTP 服务跑关键流程，输出逐项 PASS/FAIL。

为什么单独一个脚本而不是复用 pytest：
1. pytest 走 `TestClient`（进程内 ASGI），**不经过真实 uvicorn 的中间件栈与端口**；
   「实机启动验证」必须打到真的 socket 上，否则证明不了「服务能起来」。
2. 这里断言的是**用户可见的 HTTP 契约**（状态码、响应体键、Cookie 属性、审计可查），
   与 tests/ 下的单元/集成契约互补，不做重复。

用法（服务已在 8011 端口启动）：
    python scripts/verify_identity.py --base http://127.0.0.1:8011

退出码 0 = 全部 PASS；1 = 有 FAIL（详细原因打印在对应行）。
"""
from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path

import httpx

# 直接 `python scripts/verify_identity.py` 运行时，sys.path[0] 是 scripts/，
# 因此 `import app.net` 会失败。与仓库其他脚本（如 start_platform.py）一致，
# 显式把仓库根加进来，而不是要求调用方设 PYTHONPATH。
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

ADMIN_USER = "admin"
ADMIN_PWD = "VerifyPass-2026"

_results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> bool:
    _results.append((name, bool(cond), detail if not cond else ""))
    mark = "PASS" if cond else "FAIL"
    tail = f"  <- {detail}" if detail and not cond else ""
    print(f"[{mark}] {name}{tail}")
    return bool(cond)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8011")
    args = ap.parse_args(argv)
    base = args.base.rstrip("/")

    # 本机 no_proxy 里的 `[::1]` 会被 httpx 当成「端口 = :1]」并直接抛 InvalidURL，
    # 症状是**脚本自己**在建连前就崩，看起来像服务没起来。复用服务端同一份修正逻辑
    # （app.net.sanitize_proxy_env），保证验证脚本与主链路的代理口径完全一致。
    try:
        from app.net import proxy_env_problems, sanitize_proxy_env

        if proxy_env_problems():
            sanitize_proxy_env()
            print(f"[i] 已修正代理环境变量（原问题：{proxy_env_problems() or '已解决'}）")
    except Exception as exc:  # noqa: BLE001 修正失败不阻断，下面连接会给出真实错误
        print(f"[!] 代理环境修正失败：{exc}")

    suffix = uuid.uuid4().hex[:6]
    reg_user = f"verify_{suffix}"
    reg_pwd = "verifypass123"

    with httpx.Client(base_url=base, timeout=20.0, follow_redirects=False) as c:
        # ---------------- 1. 公开端点 ----------------
        r = c.get("/api/health")
        check("健康检查匿名可读", r.status_code == 200, f"{r.status_code}")
        check("响应头带 X-Request-ID", bool(r.headers.get("X-Request-ID")),
              str(r.headers.get("X-Request-ID")))

        r = c.get("/api/ready")
        check("就绪探针可读", r.status_code in (200, 503), f"{r.status_code}")

        # ---------------- 2. 注册 ----------------
        client = httpx.Client(base_url=base, timeout=20.0)
        r = client.post("/api/auth/register",
                        json={"username": reg_user, "password": reg_pwd, "display_name": "实机验证"})
        check("注册返回 201", r.status_code == 201, f"{r.status_code} {r.text[:200]}")
        body = r.json() if r.status_code == 201 else {}
        u = body.get("user") or {}
        check("注册默认角色=user", u.get("role") == "user", str(u.get("role")))
        check("注册响应含 permissions", isinstance(u.get("permissions"), list) and "qa.use" in u.get("permissions", []),
              str(u.get("permissions")))
        check("普通用户菜单为空", u.get("menus") == [], str(u.get("menus"))[:120])
        set_cookie = " ".join(r.headers.get_list("set-cookie")).lower()
        check("登录 Cookie 为 HttpOnly", "civilqa_admin=" in set_cookie and "httponly" in set_cookie,
              set_cookie[:160])

        # 注册即登录
        r = client.get("/api/auth/me")
        check("注册后 /me 可用", r.status_code == 200, f"{r.status_code}")
        me = r.json().get("user") or {}
        check("/me 含 display_name", me.get("display_name") == "实机验证", str(me.get("display_name")))

        # ---------------- 3. 重复注册 / 弱密码 / 非法用户名 ----------------
        r = client.post("/api/auth/register", json={"username": reg_user, "password": reg_pwd})
        check("重复注册 409", r.status_code == 409, f"{r.status_code}")
        check("重复注册 code=auth.username.taken", r.json().get("code") == "auth.username.taken",
              str(r.json().get("code")))

        r = client.post("/api/auth/register", json={"username": f"w{suffix}", "password": "short"})
        check("弱密码 400", r.status_code == 400, f"{r.status_code}")
        check("弱密码 code=auth.password.weak", r.json().get("code") == "auth.password.weak",
              str(r.json().get("code")))

        r = client.post("/api/auth/register", json={"username": "1bad", "password": reg_pwd})
        check("非法用户名 400", r.status_code == 400, f"{r.status_code}")

        # ---------------- 4. 普通用户权限拦截 ----------------
        for path in ("/api/stats", "/api/config", "/api/users", "/api/roles", "/api/audit",
                     "/api/monitor/overview"):
            r = client.get(path)
            check(f"普通用户访问 {path} = 403", r.status_code == 403, f"{r.status_code}")
            if r.status_code == 403:
                check(f"{path} 的 code=auth.forbidden", r.json().get("code") == "auth.forbidden",
                      str(r.json().get("code")))

        # ---------------- 5. 问答（普通用户可用） ----------------
        r = client.post("/api/chat", json={"question": "定金和订金有什么区别？", "mode": "normal"})
        check("普通用户可问答", r.status_code == 200, f"{r.status_code} {r.text[:200]}")
        sid1 = r.json().get("session_id") if r.status_code == 200 else None
        check("问答返回 session_id", bool(sid1), str(sid1))

        if sid1:
            r = client.get("/api/chat/session", params={"session_id": sid1})
            check("可取本人会话", r.status_code == 200, f"{r.status_code}")

        # ---------------- 6. 会话管理 ----------------
        r = client.get("/api/auth/sessions")
        check("会话列表可读", r.status_code == 200, f"{r.status_code}")
        items = r.json().get("items") or [] if r.status_code == 200 else []
        check("会话列表非空", len(items) >= 1, str(len(items)))
        check("会话 key 为 16 位摘要前缀", bool(items) and len(items[0]["session_key"]) == 16,
              str(items[0]["session_key"]) if items else "")
        check("恰好一个 current", sum(1 for i in items if i.get("current")) == 1,
              str([i.get("current") for i in items]))

        # 第二个会话 + 撤销
        c2 = httpx.Client(base_url=base, timeout=20.0)
        r = c2.post("/api/auth/login", json={"username": reg_user, "password": reg_pwd})
        check("第二处登录成功", r.status_code == 200, f"{r.status_code}")
        r = client.get("/api/auth/sessions")
        items = r.json().get("items") or []
        others = [i for i in items if not i.get("current")]
        check("出现两个活动会话", len(others) >= 1, str(len(items)))
        if others:
            key = others[0]["session_key"]
            r = client.delete(f"/api/auth/sessions/{key}")
            check("撤销他人会话成功", r.status_code == 200, f"{r.status_code}")
            r = c2.get("/api/auth/me")
            check("被撤销设备立即失效(401)", r.status_code == 401, f"{r.status_code}")
        c2.close()

        # ---------------- 7. 改密 ----------------
        c3 = httpx.Client(base_url=base, timeout=20.0)
        r = c3.post("/api/auth/login", json={"username": reg_user, "password": reg_pwd})
        check("改密前第二处登录", r.status_code == 200, f"{r.status_code}")
        new_pwd = "verifypass456"
        r = client.post("/api/auth/password",
                        json={"old_password": reg_pwd, "new_password": new_pwd})
        check("改密成功", r.status_code == 200, f"{r.status_code} {r.text[:200]}")
        check("改密撤销了其他会话", (r.json().get("revoked_sessions") or 0) >= 1,
              str(r.json().get("revoked_sessions")))
        check("当前会话仍有效", client.get("/api/auth/me").status_code == 200)
        check("其他会话被踢", c3.get("/api/auth/me").status_code == 401,
              str(c3.get("/api/auth/me").status_code))
        c3.close()
        c4 = httpx.Client(base_url=base, timeout=20.0)
        check("新密码可登录",
              c4.post("/api/auth/login", json={"username": reg_user, "password": new_pwd}).status_code == 200)
        check("旧密码已失效",
              c4.post("/api/auth/login", json={"username": reg_user, "password": reg_pwd}).status_code == 401)
        c4.close()

        # ---------------- 8. 管理员登录 ----------------
        admin = httpx.Client(base_url=base, timeout=20.0)
        r = admin.post("/api/auth/login", json={"username": ADMIN_USER, "password": ADMIN_PWD})
        check("管理员登录成功", r.status_code == 200, f"{r.status_code} {r.text[:200]}")
        ame = r.json().get("user") or {}
        check("管理员权限点为全量(>=17)", len(ame.get("permissions") or []) >= 17,
              str(len(ame.get("permissions") or [])))
        groups = [g.get("group") for g in (ame.get("menus") or [])]
        check("管理员菜单三组", groups == ["问答与质量", "监控平台", "身份与审计"], str(groups))

        r = admin.get("/api/stats")
        check("管理员可读 /api/stats", r.status_code in (200, 404), f"{r.status_code}")

        # ---------------- 9. 基础数据管理 ----------------
        r = admin.get("/api/roles")
        check("角色列表可读", r.status_code == 200, f"{r.status_code}")
        roles = {x["name"]: x for x in (r.json().get("items") or [])} if r.status_code == 200 else {}
        check("三个内置角色就位", {"admin", "auditor", "user"} <= set(roles), str(sorted(roles)))
        check("admin 角色权限为全量", len((roles.get("admin") or {}).get("permissions") or []) >= 17,
              str(len((roles.get("admin") or {}).get("permissions") or [])))

        r = admin.get("/api/permissions")
        check("权限点目录可读", r.status_code == 200, f"{r.status_code}")
        check("权限点目录非空", len((r.json().get("items") or [])) >= 17,
              str(len(r.json().get("items") or [])))

        # 建自定义角色 + 授权 + 删
        role_name = f"tmp_{suffix}"
        r = admin.post("/api/roles", json={
            "name": role_name, "label": "验证角色", "description": "实机验证用",
            "permissions": ["qa.use", "admin.corpus"],
        })
        check("创建自定义角色", r.status_code == 201, f"{r.status_code} {r.text[:200]}")
        r = admin.delete(f"/api/roles/{role_name}")
        check("删除自定义角色", r.status_code == 200, f"{r.status_code}")
        r = admin.delete("/api/roles/auditor")
        check("内置角色不可删(409)", r.status_code == 409, f"{r.status_code}")

        # 用户管理
        r = admin.get("/api/users", params={"q": reg_user})
        check("用户列表可按用户名过滤", r.status_code == 200 and r.json().get("total", 0) >= 1,
              f"{r.status_code} total={(r.json() or {}).get('total')}")
        uid = next((u["id"] for u in (r.json().get("items") or []) if u["username"] == reg_user), None)
        check("能定位到注册用户", uid is not None, str(uid))

        if uid:
            r = admin.patch(f"/api/users/{uid}", json={"display_name": "被管理员改名"})
            check("管理员改显示名", r.status_code == 200, f"{r.status_code}")
            r = admin.post(f"/api/users/{uid}/password", json={"password": "adminreset123"})
            check("管理员重置密码", r.status_code == 200, f"{r.status_code}")

        ame_id = ame.get("id")
        r = admin.patch(f"/api/users/{ame_id}", json={"role": "user"})
        check("不能降级自己(409)", r.status_code == 409, f"{r.status_code}")
        check("自降级 code=user.self_demote", r.json().get("code") == "user.self_demote",
              str(r.json().get("code")))

        # ---------------- 10. 配置元数据 ----------------
        r = admin.get("/api/config/schema")
        check("配置元数据可读", r.status_code == 200, f"{r.status_code}")
        schema = r.json() if r.status_code == 200 else {}
        secs = {s["name"] for s in schema.get("sections") or []}
        check("配置含 loop/retrieval/verify/llm", {"loop", "retrieval", "verify", "llm"} <= secs, str(sorted(secs)))
        check("配置元数据不含 api_key", "api_key" not in json.dumps(schema, ensure_ascii=False),
              "schema 里出现了 api_key")

        # ---------------- 11. 错误响应形状 ----------------
        r = httpx.get(f"{base}/api/auth/me", timeout=10.0)
        b = r.json()
        check("401 形状含 detail/code/request_id",
              r.status_code == 401 and {"detail", "code", "request_id"} <= set(b), str(b)[:160])
        check("401 code=auth.required", b.get("code") == "auth.required", str(b.get("code")))

        # 用**新登录**的普通用户验证 403：前面管理员重置过注册用户的密码，
        # 那个客户端的会话已被撤销（这正是重置密码应有的行为），拿它测 403 会得到 401。
        c403 = httpx.Client(base_url=base, timeout=20.0)
        r = c403.post("/api/auth/login", json={"username": reg_user, "password": "adminreset123"})
        check("重置后用新密码登录成功", r.status_code == 200, f"{r.status_code}")
        r = c403.get("/api/users")
        check("403 形状含 code", r.status_code == 403 and r.json().get("code") == "auth.forbidden",
              f"{r.status_code} {str(r.json())[:160]}")
        c403.close()

        r = admin.post("/api/users", json={"username": "x"})
        check("422 形状含 code 且 detail 为列表",
              r.status_code == 422 and isinstance(r.json().get("detail"), list)
              and r.json().get("code") == "request.invalid",
              f"{r.status_code} {str(r.json())[:160]}")

        r = admin.delete("/api/health")
        check("405 形状含 code", r.status_code == 405 and r.json().get("code") == "method.not_allowed",
              f"{r.status_code} {str(r.json())[:120]}")

        r = admin.get("/api/no-such-endpoint-xyz")
        check("未知 /api 路径 404 且含 code",
              r.status_code == 404 and "code" in r.json(), f"{r.status_code} {str(r.json())[:120]}")

        r = admin.get("/api/health", headers={"X-Request-ID": "verify-rid-0001"})
        check("客户端 request id 被沿用", r.headers.get("X-Request-ID") == "verify-rid-0001",
              str(r.headers.get("X-Request-ID")))

        # ---------------- 12. 审计留痕 ----------------
        r = admin.get("/api/audit", params={"size": 200})
        check("审计查询可读", r.status_code == 200, f"{r.status_code}")
        rows = r.json().get("items") or [] if r.status_code == 200 else []
        actions = {x["action"] for x in rows}
        for need in ("auth.register", "auth.login.success", "auth.password.change",
                     "auth.session.revoke", "user.update", "user.password.reset",
                     "role.create", "role.delete", "access.denied", "auth.login.fail"):
            check(f"审计记录含 {need}", need in actions, str(sorted(actions))[:300])

        blob = json.dumps(rows, ensure_ascii=False)
        check("审计不含密码哈希", "scrypt$" not in blob, "审计泄漏了 scrypt 哈希")
        check("审计不含明文密码", reg_pwd not in blob and new_pwd not in blob, "审计泄漏了明文密码")

        r = admin.get("/api/audit/actions")
        check("审计动作清单可读", r.status_code == 200 and bool(r.json().get("items")),
              f"{r.status_code}")

        # 越权拒绝必须留痕且能看出缺哪个权限点
        denied = [x for x in rows if x["action"] == "access.denied"]
        check("越权拒绝有审计", bool(denied), str(len(denied)))
        check("越权审计记录了缺失的权限点",
              any("admin.users" in (x.get("after") or "") or "admin.roles" in (x.get("after") or "")
                  or "monitor.read" in (x.get("after") or "") for x in denied),
              str([x.get("after") for x in denied][:5])[:300])

        # ---------------- 13. 前端 SPA ----------------
        r = c.get("/")
        check("问答页可访问(200)", r.status_code == 200, f"{r.status_code}")
        check("返回 HTML", "text/html" in r.headers.get("content-type", ""),
              r.headers.get("content-type", ""))
        r = c.get("/admin/login")
        check("登录页可访问(200)", r.status_code == 200, f"{r.status_code}")
        r = c.get("/admin/audit")
        check("深链回落 SPA(200)", r.status_code == 200, f"{r.status_code}")

        client.close()
        admin.close()

    total = len(_results)
    passed = sum(1 for _, ok, _ in _results if ok)
    failed = total - passed
    print("-" * 68)
    print(f"实机验证：{passed}/{total} PASS，{failed} FAIL")
    if failed:
        print("失败项：")
        for name, ok, detail in _results:
            if not ok:
                print(f"  - {name}: {detail}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
