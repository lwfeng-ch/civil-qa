# Spec：企业级业务基座（P0 + P1）

> 版本：v1.0 · 2026-10-21
> 状态：**P0 已实施**（身份、归属、鉴权、审计、PII、前端登录）；P1 待第二批
> 关联计划：`docs/plans/2026-10-21-enterprise-baseline.md`（原始）、`docs/plans/2026-10-21-enterprise-baseline-p0.md`（P0 修订版，实际执行）
> 校验报告：`docs/specs/2026-10-21-enterprise-baseline-review.md`

## 1. 背景与问题

系统算法层已完成（受控循环、六门控、五步验收、混合检索 + 元数据两级治理），但业务层没有「主体」这一概念：

| 事实 | 位置 | 后果 |
|---|---|---|
| 管理接口无鉴权 | `app/api/admin.py` 模块 docstring 明写「单体本地运行，不加鉴权」 | 任意人能改模型端点、读全部会话 |
| 会话无归属 | `ChatStore` 的 `sessions` 表无 owner 列 | `GET /api/chat/sessions` 返回全库会话，拿到 sid 即可续写 |
| 无配额限流 | `LoopConfig.token_budget` 只是单次运行闸门 | 单用户可耗尽 API 额度 |
| 无成本口径 | `obs_traces` 有 tokens_in/out，无单价与聚合 | 无法回答「一次问答多少钱」 |
| 无服务级降级 | `Retriever` 有 `_vector_down` 局部降级 | LLM 端点故障时整站直接报错 |
| 无反馈闭环 | 无表、无接口 | badcase 不沉淀，效果停在上线当天 |
| PII 裸奔 | `pii` 仅在 `obs/store.py:redact` 落库时处理 | 当事人手机号/证件号原样进入模型上下文 |

本 spec 的目标是把系统从「能跑」推到「有主体边界、可计量、可降级、可回流」。

## 2. 范围

### 2.1 本次包含（P0 + P1）

| 编号 | 能力 | 级别 |
|---|---|---|
| FR-1 | 匿名 owner 身份 + 管理端账号登录 | P0 |
| FR-2 | 会话归属校验与越权隔离 | P0 |
| FR-3 | 管理端点统一鉴权（含 monitor 模块） | P0 |
| FR-4 | 审计日志（登录、配置变更、索引重载、越权） | P0 |
| FR-5 | 入模与落库 PII 脱敏 | P0 |
| FR-6 | 令牌桶限流 + 日配额 + 并发闸门 | P1 |
| FR-7 | 成本核算与成本看板数据 | P1 |
| FR-8 | LLM 熔断与降级回答 | P1 |
| FR-9 | 回答反馈（点赞/点踩）与运营处理 | P1 |
| FR-10 | 质量看板指标接口 | P1 |
| FR-11 | 评测回归门禁脚本 | P1 |
| FR-12 | 前端：登录页、路由守卫、反馈按钮、质量卡片 | P1 |

### 2.2 明确不做（P2 及以后）

- 多租户真实隔离（只预留 `owner_id` 语义，不引入 `tenant_id`）
- 语料版本状态机与发布审核流
- PostgreSQL + pgvector 迁移
- SSE 断线续传、Redis 分布式限流（当前单实例内存实现，多实例时再替换）
- CSRF 双提交令牌（理由见 §7.3）
- 姓名的 NER 脱敏（正则不可靠，见 §7.4）

## 3. 硬约束

1. **不得修改 `app/loop/`、`app/verify/`、`app/retrieval/` 的内部逻辑**。本 spec 只在外围加壳。唯一例外：`admin.py` 中 `_make_engine` 的 driver 包装点。
2. **不新增第三方依赖**。密码哈希用 `hashlib.scrypt`，令牌用 `secrets`，限流用内存结构。
3. **SQLite 向前兼容**：`ALTER TABLE ADD COLUMN` + 默认值，不得 `DROP`/重建已有表；老数据必须可读。
4. **测试必须离线**：不得依赖网络，`CIVIL_QA_OFFLINE=1` 下所有新增测试可跑。
5. **并行会话安全**：`app/api/monitor.py`、`app/observe/` 由其他会话维护，本 spec 只通过 `include_router(dependencies=...)` 保护，不改其内部。
6. **SSE 鉴权必须走 Cookie**：前端用 `EventSource`（`web/src/api.js:openStream`），无法附加 `Authorization` 头。

## 4. 身份模型

```
请求 → 解析 Cookie
  ├─ civilqa_admin=<opaque>  → 查 admin_sessions → users(role=admin)  → owner_id = "u:<id>"
  ├─ civilqa_owner=<opaque>  → 匿名                                     → owner_id = "a:<id>"
  └─ 都没有                  → 新建匿名，Set-Cookie                     → owner_id = "a:<id>"
```

- **匿名用户**：可问答、可看自己的会话、可提交反馈；不可访问任何 `/api` 管理端点。
- **管理员**：登录后 owner 切换为 `u:<id>`；登录时把当前浏览器匿名会话迁移到该用户（避免「登录后看不到刚才的对话」）。
- **遗留会话**：`owner_id = ''`（迁移前的历史数据）只有管理员可读，匿名访问一律 404。

## 5. 功能规格与验收标准

### FR-1 身份与登录

| 项 | 规定 |
|---|---|
| 匿名 Cookie | 名 `civilqa_owner`，值 `a_<32 hex>`，`HttpOnly`，`SameSite=Lax`，`Path=/`，`Max-Age=31536000` |
| 管理 Cookie | 名 `civilqa_admin`，值 `secrets.token_urlsafe(32)`，`HttpOnly`，`SameSite=Lax`，`Path=/`，`Max-Age=8h` |
| 令牌存储 | 只存 `sha256(token)`，原文不落库 |
| 密码哈希 | `scrypt(n=2^14, r=8, p=1)`，格式 `scrypt$16384$8$1$<salt_b64>$<hash_b64>` |
| 初始管理员 | 用户名取 `CIVIL_QA_ADMIN_USER` → `config.auth.bootstrap_user` → `admin`；密码取 `CIVIL_QA_ADMIN_PASSWORD` → `config.auth.bootstrap_password` → 随机 16 位并写入 `data/bootstrap_admin.txt` 且打印一次 |
| 登录失败限制 | 同一 IP 5 分钟内失败 5 次 → 429，冷却 5 分钟 |
| 登出 | 删除 `admin_sessions` 行 + 清 Cookie |

**接口**

| 方法 | 路径 | 入参 | 成功 | 失败 |
|---|---|---|---|---|
| POST | `/api/auth/login` | `{username, password}` | 200 `{user:{id,username,role}, expires_at}` + Set-Cookie | 401 统一「用户名或密码错误」；429 失败过多 |
| POST | `/api/auth/logout` | — | 200 `{ok:true}` + 清 Cookie | — |
| GET | `/api/auth/me` | — | 200 `{user:{...}}` | 401 `{detail:"未登录"}` |

**验收**：未登录访问 `/api/auth/me` → 401；正确密码 → 200 且响应含 `Set-Cookie: civilqa_admin=...; HttpOnly`；错误密码连续 5 次 → 第 6 次 429。

### FR-2 会话归属

- `sessions` 表新增 `owner_id TEXT NOT NULL DEFAULT ''`，索引 `(owner_id, updated_at DESC)`。
- `ChatStore` 全部读写方法增加 `owner_id` 参数：`create(title, owner_id)`、`recent(limit, owner_id)`、`owns(sid, owner_id)`、`messages(sid)`（调用方先 `owns` 校验）。
- `/api/chat/*` 的 `_resolve_session` 改为：`sid` 存在且 `owns` → 复用；`sid` 存在但不属于当前 owner → **404「会话不存在」**（不泄露存在性）；`sid` 为空 → 新建。
- `/api/chat/sessions` 只返回当前 owner 的会话。
- 管理员查看全量会话：用已有的 `GET /api/monitor/sessions`，不通过用户端接口。

**验收**：A 浏览器创建会话 → B 浏览器带 A 的 `session_id` 请求 `/api/chat/session` → 404；`/api/chat/sessions` 在 B 浏览器返回空列表。

### FR-3 管理端点鉴权

- 新建 `require_admin` 依赖：解析 `civilqa_admin` → 校验未过期未吊销 → 返回 `AdminUser`；失败 401。
- `admin` router 通过 `APIRouter(prefix="/api", dependencies=[Depends(require_admin)])` 整体保护；`/api/health` 拆到独立公开 router。
- 用户端端点迁出到 `app/api/chat.py`（`/api/chat/*`），只依赖 `require_owner`，不要求登录。
- `monitor` router 在 `include_router(monitor_router, dependencies=[Depends(require_admin)])` 处保护，不改 `monitor.py`。

**验收**：匿名访问 `/api/stats`、`/api/config`、`/api/monitor/overview` 全部 401；管理员 200；`/api/health` 匿名 200；`/api/chat` 匿名 200。

### FR-4 审计

表 `audit_log`（`data/auth.db`）：

```sql
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  actor TEXT NOT NULL,        -- u:1 / a:xxxx / anon
  role TEXT NOT NULL,         -- admin / user / anon
  action TEXT NOT NULL,       -- auth.login.success / config.update / index.reload / access.denied / feedback.review
  target TEXT,
  before TEXT,                -- JSON，密钥字段已剔除
  after TEXT,
  ip TEXT,
  result TEXT NOT NULL        -- ok / denied / error
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts DESC);
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_log(action, ts DESC);
```

记录点：登录成功/失败、登出、`PUT /api/config`（before/after diff）、`POST /api/reload`、`PATCH /api/feedback/{id}`、401/403 拒绝（同 IP 同路径 60 秒内只记一条，防刷爆表）。
写入失败只记 warning，**不得影响主请求**。

**验收**：改一次配置后 `audit_log` 出现一条 `config.update`，`before/after` 不含 `api_key`；无鉴权访问 `/api/config` 产生 `access.denied` 且 60 秒内不重复。

### FR-5 PII 脱敏

`app/security/pii.py`：

| 类型 | 正则 | 替换 |
|---|---|---|
| 手机号 | `(?<!\d)1[3-9]\d{9}(?!\d)` | `[手机号]` |
| 身份证 | `(?<!\d)\d{17}[\dXx](?!\d)` | `[身份证号]` |
| 银行卡 | `(?<!\d)\d{16,19}(?!\d)` | `[银行卡号]` |
| 邮箱 | `[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}` | `[邮箱]` |

- 顺序：身份证 → 银行卡 → 手机号 → 邮箱（先长后短，避免 18 位被 11 位规则切碎）。
- 接口：`mask(text: str) -> tuple[str, list[str]]`，第二项为命中类型列表（不含原值）。
- 应用：`/api/chat`、`/api/chat/stream`、`/api/ask` 的 `question` 入模前脱敏；落库默认存脱敏文本，并在 `messages.meta` 写 `{"pii_types": [...]}`。
- 开关：`security.mask_pii`（默认 true）、`security.store_masked`（默认 true）。
- 不做姓名：`张三`/`李四` 无法用正则可靠识别，误杀法律术语（如「本人」「相对人」）的代价高于收益；改为在提示词中要求不复述当事人身份（P2）。

**验收**：`mask("我叫张三，手机13800138000，身份证110101199001011234")` 返回文本含 `[手机号]`/`[身份证号]` 且不含原数字；类型列表为 `["身份证号","手机号"]`；聊天请求落库内容不含 11 位手机号。

### FR-6 限流与配额

配置段（`config.yaml`）：

```yaml
guard:
  enabled: true
  rpm: 12                  # 每 owner 每分钟请求数
  burst: 4                 # 令牌桶容量
  daily_requests: 200      # 每 owner 每日问答次数
  daily_tokens: 2000000    # 每 owner 每日 token 额度
  max_concurrency: 4       # 全局同时进行的问答数
  breaker_failures: 5
  breaker_cooldown_s: 60
```

- 令牌桶：进程内 `dict[owner_id, Bucket]`，`threading.Lock` 保护，按 `rpm/60` 速率补充，容量 `burst`。
- 日配额：表 `usage_daily(owner_id, day, requests, tokens, updated_at)`，主键 `(owner_id, day)`；请求前检查，请求后累加 `tokens`。
- 并发闸门：`threading.BoundedSemaphore(max_concurrency)`，`acquire(timeout=1.0)` 失败 → 429。
- 超额响应：`429 {"detail": "今日问答额度已用完，请明天再试", "scope": "daily_tokens", "retry_after_s": N}` + `Retry-After` 头。
- **移除 `admin.py` 的全局 `_lock`**：它把所有问答串行化，多用户互相饿死。改为只保护 retriever 懒加载的 `_retriever_lock`。依据：`Engine` 每次请求新建，`Retriever` 搜索路径只读，`_vector_down/_rerank_down` 是幂等置位。

**验收**：连发 20 次（`rpm=12, burst=4`）第 17 次起 429；两个不同 Cookie 的 owner 互不影响；`daily_requests=1` 时第二次 429 且 `scope=daily_requests`。

### FR-7 成本核算

配置段：

```yaml
pricing:
  input_per_1k: 0.0        # 元 / 千 input token，0 表示不计价
  output_per_1k: 0.0
  currency: CNY
```

- `app/guard/cost.py`：`estimate(tokens_in, tokens_out, pricing) -> float`。
- 全局口径：`GET /api/monitor/cost?hours=24` 聚合 `obs_traces` 的 `tokens_in/tokens_out`（按 provider/model 分组），返回 `{total, by_model[], by_day[]}`。
- 单用户口径：`usage_daily.tokens × 加权单价`（`(input_per_1k + output_per_1k)/2`），接口 `GET /api/usage?days=7` 返回按 owner 的用量与估算成本。展示文案必须标注「估算」，因为 `RunResult.tokens` 不区分 in/out。

**验收**：单价全 0 时成本为 0 且不报错；设置 `input_per_1k=0.001` 后，1000 input token 的估算值为 0.001。

### FR-8 熔断与降级

- `app/guard/breaker.py`：三态 `closed → open → half_open`；连续失败 `breaker_failures` 次转 open，冷却 `breaker_cooldown_s` 后放 1 个探测请求。
- `BreakerDriver` 包装 `Driver.decide`：open 时抛 `ServiceDegraded`。
- 降级路径（`chat` / `chat_stream` 捕获 `ServiceDegraded`）：
  1. 用 `Retriever.search(question)` 取 top3 条；
  2. 返回 `status="degraded"`、`gate="llm_breaker"`、`answer="模型服务暂时不可用，先为你列出可能相关的条文，请稍后重试或咨询律师。"` + 这 3 条引用；
  3. 不写 `messages` 的 assistant 行？**要写**，否则前端会话断裂；`meta.degraded=true`。
- 熔断状态通过 `GET /api/health` 暴露 `"breaker": "closed|open|half_open"`。

**验收**：注入必失败的 fake driver 连续 5 次后，第 6 次不调用 driver 直接返回 degraded 且含 3 条引用；冷却后成功一次即恢复 closed。

### FR-9 反馈

表（`data/sessions.db`）：

```sql
CREATE TABLE IF NOT EXISTS feedback (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL,
  message_id INTEGER NOT NULL,
  owner_id TEXT NOT NULL,
  rating INTEGER NOT NULL,     -- 1 / -1
  reason TEXT,                 -- 可选枚举：wrong_article / wrong_conclusion / missing_info / too_long / other
  comment TEXT,
  created_at REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'open',   -- open / accepted / rejected
  reviewed_by TEXT,
  reviewed_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_fb_unique ON feedback(message_id, owner_id);
```

- `POST /api/chat/feedback`：校验 owner 拥有该 session、`message_id` 属于该 session 且 `role='assistant'`，否则 404。同一消息重复提交做 upsert（更新 rating）。
- `GET /api/feedback?status=open&limit=50`（admin）
- `PATCH /api/feedback/{id}`（admin）`{status:"accepted"|"rejected"}` + 审计
- `GET /api/feedback/export`（admin）→ JSONL 评测候选（`{question, answer, citations, rating, reason}`）

**验收**：匿名用户对他人 message_id 提交反馈 → 404；重复提交只留一条且 rating 更新；accepted 后导出 JSONL 含该条。

### FR-10 质量看板

`GET /api/monitor/quality?hours=24`（admin）：

```json
{
  "window_hours": 24,
  "status": {"passed": 120, "degraded": 8, "give_up": 12, "blocked": 3, "error": 1},
  "refusal_rate": 0.08,
  "degrade_rate": 0.055,
  "retry_rate": 0.12,
  "gate": {"max_turns": 5, "no_progress": 3},
  "latency_ms": {"p50": 4200, "p95": 18000},
  "avg_rounds": 2.4,
  "cost": {"total": 0.42, "currency": "CNY", "priced": true},
  "feedback": {"up": 30, "down": 4, "useful_rate": 0.88}
}
```

- 数据源：`obs_traces`（status/gate/latency/rounds/tokens）+ `feedback`（跨库分别查后合并）。
- 观测库不可用时返回 `{"available": false}` 而不是 500。

**验收**：`CIVIL_QA_OBS=0` 时返回 200 且 `available=false`；有数据时 `status` 各项之和等于窗口内 trace 数。

### FR-11 评测回归门禁

- `scripts/eval_gate.py`：以 fake 模式跑 `data/eval/questions.jsonl`，与 `data/eval/baseline.json` 比较 `pass_rate`，低于 `baseline.pass_rate - 0.05` 时退出码 1。
- 基线不存在时写出基线并退出 0，打印「已生成基线，请提交」。
- 只作为结构回归（fake 模式），真实模型指标仍需人工跑。

**验收**：无基线 → 生成文件 + exit 0；把基线 `pass_rate` 改成 0.99 → exit 1 并打印差值。

### FR-12 前端

| 页面 | 改动 |
|---|---|
| `Login.vue` | 新增，`/admin/login`，用户名/密码，错误提示，登录后跳 `/admin/dashboard` |
| `main.js` | 新增 login 路由（无侧栏布局）；`beforeEach` 访问 `/admin/*` 先调 `/api/auth/me`，401 → `/admin/login` |
| `api.js` | `req` 加 `credentials:'include'`；`openStream` 加 `{withCredentials:true}`；401 抛 `AuthError`；新增 `auth.login/logout/me`、`feedback.submit`、`monitor.quality/cost` |
| `App.vue` | 侧栏底部显示当前管理员 + 退出登录；健康检查仍公开 |
| `Chat.vue` | assistant 消息下加 👍/👎（点踩后展开原因选择）；提交带 `message_id`；401 不影响匿名问答 |
| `Dashboard.vue` | 新增「质量与成本」卡片：降级率、拒答率、P95、今日成本、好评率 |

- 构建必须用 `python scripts/build_web.py`（esbuild 中文路径限制）。

**验收**：未登录直接访问 `/admin/dashboard` 被重定向到 `/admin/login`；登录后各页正常；点踩后管理端 `/api/feedback` 能查到；`/` 匿名问答不受影响。

## 6. 数据模型变更

`data/auth.db`（新库）：

```sql
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'admin',
  created_at REAL NOT NULL,
  last_login_at REAL,
  disabled INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS admin_sessions (
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL,
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  last_seen_at REAL,
  ip TEXT,
  user_agent TEXT
);
CREATE INDEX IF NOT EXISTS idx_admin_sessions_exp ON admin_sessions(expires_at);
CREATE TABLE IF NOT EXISTS usage_daily (
  owner_id TEXT NOT NULL,
  day TEXT NOT NULL,
  requests INTEGER NOT NULL DEFAULT 0,
  tokens INTEGER NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL,
  PRIMARY KEY (owner_id, day)
);
```

`data/sessions.db`：`sessions` 加 `owner_id`；新增 `feedback` 表。

`data/observability.db`：**不改结构**（由并行会话维护），成本从现有 `tokens_in/tokens_out` 聚合。

迁移执行：各 store 初始化时 `PRAGMA table_info` 检查列是否存在，缺则 `ALTER TABLE`；迁移幂等。

## 7. 安全设计取舍

### 7.1 令牌选择：opaque token 而非 JWT

选择 opaque + 数据库会话，因为本系统只有一个后端消费令牌，且**需要可撤销**（管理员禁用账号、登出即失效）。JWT 的无状态优势在这里用不上，撤销还得再引入黑名单。代价是每次请求一次 SQLite 查询（有主键索引，微秒级）。

### 7.2 Cookie 而非 Header

`EventSource` 不能设置请求头。选 `HttpOnly` Cookie 同时解决 SSE 鉴权与 XSS 窃取令牌两个问题。代价是必须处理 CSRF。

### 7.3 CSRF：SameSite=Lax 足够，不做双提交令牌

所有写操作都是 `POST/PUT/PATCH` + `application/json`，跨站表单无法构造该 Content-Type，且 `Lax` 不随跨站 POST 发送 Cookie。再加一层：写操作要求 `Content-Type: application/json`，否则 415。不做双提交令牌，因为收益不足以抵消前端与移动端的复杂度（YAGNI）。

### 7.4 PII：只做确定性模式

手机号、身份证、银行卡、邮箱有稳定格式，正则误杀率低。姓名需要 NER 模型，单靠正则会把「本人」「法人」「相对人」误判，破坏法律语义。所以姓名的处理放在提示词层（不复述当事人身份），不在代码层做替换。

## 8. 可观测与度量

新增指标（全部可从现有表算出）：

| 指标 | 口径 |
|---|---|
| 降级率 | `status IN ('degraded') / total` |
| 拒答率 | `status='give_up' / total` |
| 重试率 | `attempts > 0 / total` |
| 门控分布 | `GROUP BY gate` |
| P50/P95 | `latency_ms` 分位 |
| 好评率 | `up / (up + down)` |
| 日成本 | `SUM(tokens_in)*in_price/1000 + SUM(tokens_out)*out_price/1000` |

## 9. 验收清单（可执行）

```bash
# 1. 全量测试（离线）
pytest -q                      # 期望：全绿，且新增用例覆盖 FR-1..FR-10

# 2. 鉴权冒烟
python -m app.cli serve &
curl -i http://127.0.0.1:8000/api/stats            # 期望 401
curl -i -c /tmp/c.txt -X POST http://127.0.0.1:8000/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"<bootstrap>"}'   # 期望 200 + Set-Cookie
curl -i -b /tmp/c.txt http://127.0.0.1:8000/api/stats  # 期望 200

# 3. 越权隔离
# 浏览器 A 建会话，浏览器 B 用该 session_id 请求 /api/chat/session → 404

# 4. 配额
# 连续请求超过 daily_requests → 429，detail 含「额度」

# 5. 反馈
# 点踩后 GET /api/feedback（带管理 Cookie）→ 有记录

# 6. 前端构建
python scripts/build_web.py    # 期望：web/dist 更新，无 esbuild 报错
```

## 10. 风险与缓解

| 风险 | 影响 | 缓解 |
|---|---|---|
| `admin.py` 拆分路由引入回归 | 现有前端 404 | 前端路径不变（`/api/chat/*` 保持），拆分后先跑 `pytest tests/test_api.py` |
| 已有 `test_api.py` 直接访问管理端点 | 加鉴权后全红 | conftest 提供 `admin_client` fixture，改造现有用例 |
| 去掉全局 `_lock` 后并发问题 | 检索器状态竞争 | 只保留 retriever 懒加载锁；`_vector_down/_rerank_down` 为幂等置位，可接受 |
| Cookie 在 5173→8000 跨源不生效 | 开发环境登录失败 | `credentials:'include'` + CORS `allow_credentials=True` 已具备；`SameSite=Lax` 对 localhost 不同端口视为同站 |
| 并行会话同时改 `server.py` | 冲突 | 改动前 `git diff` 确认；只追加 include 与 router 注册，不改现有行 |
| 熔断误判（单次网络抖动） | 短暂降级 | 阈值 5 次 + 冷却 60s，half-open 单探测 |

## 11. 与论文的对应关系

| 论文位置 | 可用素材 |
|---|---|
| 系统设计章 | 身份模型、鉴权链路、配额与降级分层图 |
| 安全与可靠性 | 「为什么用 opaque token 不用 JWT」「为什么不做 CSRF 双提交」的取舍论证 |
| 实验章 | 质量看板指标（降级率/拒答率/成本）、反馈回流样本 |
| 不足与展望 | 单实例内存限流、未做多租户、未做语料版本治理 |
