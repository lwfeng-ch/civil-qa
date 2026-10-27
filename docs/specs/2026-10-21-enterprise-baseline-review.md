# 校验报告：企业级业务基座 spec / plan

> 校验对象：`docs/specs/2026-10-21-enterprise-baseline.md`、`docs/plans/2026-10-21-enterprise-baseline.md`
> 校验方式：两名只读审查员独立对抗审查（安全架构 / 可执行性），各自对照现有源码逐行核对
> 结论：**需修订后执行**。规格方向正确，计划代码存在 13 处 BLOCKER，其中 6 处会导致服务无法启动，2 处导致 P0 交付即不达标。
> 处理：P0 部分按本报告重写为 `docs/plans/2026-10-21-enterprise-baseline-p0.md`；原 2527 行计划保留作 P1 参考，不直接执行。

---

## 一、BLOCKER（不修则不可执行）

| 编号 | 位置 | 问题 | 后果 |
|---|---|---|---|
| B1 | plan L668/L1016 | `from .deps import ...` 指向不存在的 `app/api/deps.py` | `import app.api.server` 直接 ImportError，服务起不来 |
| B2 | plan L674 | `APIRouter(dependencies=[Depends(...)])` 但 `Depends` 未导入 | NameError |
| B3 | plan L1219 | `CREATE INDEX ... sessions(owner_id)` 写进 SCHEMA，先于 `_migrate` 的 ALTER 执行 | 旧库 `no such column: owner_id`，`monitor.py` import 期构造 ChatStore 即崩 |
| B4 | plan L1222 | `_migrate` 只有定义，`__init__` 未调用 | 老库 16 条会话不可读写 |
| B5 | plan L2295 | 登录路由以注释给出，未真正注册 | `/admin/login` 经兜底重定向回 `/`，登录页永远不可达 |
| B6 | plan L2354 | Chat.vue 使用未定义的 `lastIndex`，`feedback` 未导入 | `ReferenceError`，回答不渲染、发送状态不复位 |
| B7 | plan L1674 | chat.py 的 import 改成 `STORE/cfg/make_engine`，函数体仍用 `_store/_cfg/_make_engine` | 每次问答 NameError |
| B8 | plan L2448 | 「pytest 全绿」不成立：`tests/test_observe.py:224` 匿名访问 `/api/monitor/status`，加鉴权后必 401 | Task 9 永远无法通过 |
| B9 | 全局 | PII 脱敏只创建了函数，`/api/chat`、`/api/chat/stream`、`/api/ask` 均未接线；Task 9 却标记 ✅ | FR-5（P0）交付即不满足 |
| B10 | spec L70 | 「登录时迁移匿名会话」在 2527 行计划中零实现；若按最直白写法 `WHERE owner_id IN ('', 当前cookie)`，首个登录者会独占全部历史会话 | 越权 + 历史数据归属错乱 |
| B11 | plan L1750 | SSE 的 `sem.acquire()` 在路由层、`release()` 在 `gen()` 内的线程；客户端首包前断开则许可永久泄漏 | 4 次刷新后全站问答恒 429 |
| B12 | plan L1687 | 配额/令牌桶只按 `owner_id` 计数，而匿名 owner 是服务端即时签发的 | 删 Cookie 即重置额度，限流形同虚设 |
| B13 | plan L1909 | `ON CONFLICT DO UPDATE` 后 `lastrowid` 不更新 | 反馈重复提交返回错误 id |

---

## 二、MAJOR（影响正确性或功能达标）

| 编号 | 问题 | 修复方向 |
|---|---|---|
| M1 | `require_admin` 不校验 `role`，只有 401 没有 403 | 增加角色判断，补 403 用例 |
| M2 | CSRF 结论与事实不符：`/api/chat/stream`、`/api/ask/stream`、`/api/eval/run` 是 GET 但有写副作用；承诺的 415 中间件未实现 | 保留 GET 但记录残余风险；对 POST/PUT/PATCH 强制 JSON |
| M3 | `/api/article` 被并入 admin，匿名用户点引用 401 | 迁到 public router |
| M4 | 前端守卫只覆盖 `/admin`，`/obs/*` 全部 401 | 守卫加 `/obs` |
| M5 | 非流式 `/api/chat` 未捕获 `ServiceDegraded`，熔断时 500 | 两条路径都降级 |
| M6 | 降级结果不入观测库，`degrade_rate` 恒 0 | 降级路径单独开 trace |
| M7 | 429 在 SSE 上前端只看到「连接中断」 | 限流检查移入 SSE 工作线程，通过事件下发 |
| M8 | PII 正则实测误杀：`13500000000元` → `[手机号]`；18 位卡号被判成身份证；带空格/15 位旧证漏检 | 身份证加校验位、手机号排除金额后缀、补分隔符变体 |
| M9 | 删 `_lock` 后 `retriever()` 锁外二次读取，`/api/reload` 并发时可能返回 None 并静默重建索引 | 双检 + reset 持锁 |
| M10 | `sessions.db` 无 WAL/timeout，删锁后并发写会 `database is locked` | WAL + busy_timeout |
| M11 | spec 的 `/api/monitor/cost`、`/api/feedback/export` 无任何 Task 实现 | 补路由或明确降级 |
| M12 | `persist=True` 会把 bootstrap 密码写回 `config.yaml` | 与 api_key 同策略剔除 |
| M13 | 测试读真实 `data/sessions.db` 与 `data/observability.db`，结果依赖本机数据 | 测试注入临时库 |
| M14 | Task 4 越权 sid 静默新建会话，与 spec「404 不泄露存在性」冲突 | 统一为 404 |
| M15 | 老会话 `owner_id=''` 连管理员也读不到 | `owns` 对 `u:` 前缀放行 |
| M16 | `ChatStore.messages` 的 SELECT 不含 `id`，刷新后反馈按钮失效 | 返回 `message_id` |
| M17 | 每个 store 方法新建连接且从不 close（`with conn` 只提交不关闭） | `contextlib.closing` |
| M18 | `api.js` 代码块若整文件替换会删掉 `api/monitor/openStream` 等全部导出 | 明确「只替换 req，保留其余」 |

---

## 三、复核通过、无需改动的判断

- `hashlib.scrypt(n=16384, r=8, p=1, dklen=32)` 需 16 MiB，低于 OpenSSL 默认 32 MiB `maxmem`，**不会抛 ValueError**（单次约 0.29s，登录接口需限流）。
- `@app.middleware("http")` 在 `call_next` 前写 `request.state`，依赖可读；SSE 的 GET 在中间件里能读到 Cookie。
- `include_router(monitor_router, dependencies=[Depends(require_admin)])` 确实对每条路由生效，且全仓库只有一个挂载点，无旁路。
- `ALTER TABLE sessions ADD COLUMN owner_id TEXT NOT NULL DEFAULT ''` 在 SQLite 合法且可重复执行（需 PRAGMA 判列）。
- 计划任务依赖图无环，Task 1→9 可串行执行。

---

## 四、执行口径调整

1. **范围**：本批只执行 P0（身份、归属、鉴权、审计、PII）+ 前端登录。P1（限流、成本、熔断、反馈、看板、门禁）留待第二批，因其依赖 P0 的 owner 模型。
2. **不自动 git commit**：工作区存在并行会话的未提交改动，本批只改文件 + 跑测试，由用户统一提交。
3. **测试策略**：`conftest` 固定 `CIVIL_QA_ADMIN_PASSWORD` 与按 PID 隔离的 `CIVIL_QA_AUTH_DB`，提供 `admin_client` fixture；现有 `test_api.py`、`test_observe.py` 改用该 fixture。
4. **验收**：`pytest -q` 全绿 + 未登录 401 / 匿名问答 200 / 越权 sid 404 / 落库无手机号 / 前端构建成功。
