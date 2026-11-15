# 基于 Agent Loop 与 RAG 的民事法律智能问答系统

> 模型只保留「规划检索」与「提交答案」两项权力；何时停机、答案是否合格、引用是否可信，全部由确定性代码判断。

语料：《中华人民共和国民法典》7 编 1260 条（2021-01-01 施行）。

---

## 一、技术框架

| 层 | 选型 | 为什么是它 |
|---|---|---|
| 语言 / 服务 | Python 3.11 · FastAPI · asyncio · SSE | 流式推送检索与作答过程，答辩可现场演示 |
| 编排 | **自研受控循环**（不用 LangGraph / AutoGen） | 门控、验收、回填必须是可逐行解释的代码；框架会把控制权藏进抽象里，论文无法展开 |
| 词法检索 | jieba + BM25（含法律术语词典、字二元组、条号精确通道） | 条号、罪名、术语这类精确匹配，向量做不好 |
| 语义检索 | NVIDIA `nemotron-3-embed-1b`（2048 维，passage/query 双输入类型） | 口语与法条措辞差异大，纯词法必漏 |
| 融合 | RRF（Reciprocal Rank Fusion） | 不依赖两路分数量纲，工程上最稳 |
| 精排 | NVIDIA `nemotron-3.5-rerank-8b`（retrieval 端点） | 召回负责不漏，精排负责排准；条文措辞高度相似时是决定性的一层 |
| 结构化存储 | SQLite（条文元数据 / 会话 / 评测） | 零外部服务、断网可演示、元数据过滤可用 SQL 验证 |
| 索引文件 | JSONL（条文）+ pickle（BM25）+ npy/npz（向量） | 可重建、可 diff、可入版本库审计 |
| 可观测 | 一行一事件 JSONL 轨迹 | 每次运行可复算，实验章的数据来源 |

**不用重型 Agent 框架的理由**：毕设要回答的是「控制权放在哪里」，而不是「谁会调框架」。框架封装掉的恰恰是本题要论证的部分。

---

## 二、数据怎么存

### 2.1 条文主表（SQLite `data/index/corpus.db`）

```sql
articles(
  id TEXT PRIMARY KEY,        -- 《民法典》#第577条（稳定引用 ID）
  law, law_abbr,
  article_no INTEGER,         -- 577（阿拉伯，用于比对）
  article_no_cn TEXT,         -- 第五百七十七条（原文写法）
  part, subpart, chapter, section,   -- 编/分编/章/节
  text TEXT,                  -- 条文全文（含各款）
  char_len INTEGER,
  effective_date, status,     -- 2021-01-01 / 现行有效
  source_file
)
```

三个索引：`article_no`（条号精确查询）、`(part, chapter)`（编章过滤）、`status`（时效过滤）。
另有 `articles_fts`（FTS5 trigram）作为第二路词法召回。

**为什么不是「一个大 JSON」**：元数据过滤本质是结构化查询，用 SQL 才能验证「过滤条件到底排除了哪些条」；JSON 遍历既慢又不可审计。

**规模化路径**：10 万条以上把 `articles` 迁到 PostgreSQL + pgvector，检索接口不变，只换 repository 实现。

### 2.2 索引文件

| 文件 | 内容 | 是否入库 |
|---|---|---|
| `data/index/articles.jsonl` | 条文全量，一行一条 | 可重建，不入库 |
| `data/index/bm25.pkl` | 分词后的倒排统计 | 可重建，不入库 |
| `data/index/vectors.npz` | 条文向量矩阵 + id 映射 | 可重建，不入库 |
| `data/raw/minfadian/*.md` | 原始语料 | **入库**（可复现的前提） |
| `logs/traces.jsonl` | 运行轨迹 | 不入库 |

---

## 三、如何精准命中法条

单靠「向量相似度」或「BM25」都不够。真正的精度来自四级管线：

```
问题
 ├─ ① 查询理解：超范围拦截 → 案由/编章识别 → 口语-法言法语归一 → 显式条号抽取
 ├─ ② 多路召回：BM25(词法) + Dense(语义) + 条号通道(精确)
 ├─ ③ 元数据治理：硬过滤(时效/版本) + 软先验(编章加权)
 ├─ ④ 融合与精排：RRF → cross-encoder → top-k
 └─ ⑤ 条文扩展：款级子块命中 → 回填父条全文（用于作答与引用）
```

### 3.1 元数据过滤：能，但必须分三种用法

这是最容易做错的地方。**不是所有元数据都适合当 WHERE 条件。**

| 用法 | 适用维度 | 处理方式 | 做错的后果 |
|---|---|---|---|
| **硬过滤** | 时效状态、法律版本、用户显式点名的条号 | 前置排除 / 精确通道 | 引用已废止法条，答案直接错 |
| **软先验** | 编、分编、章 | 只做加权（1.0±0.3），不做过滤 | 跨编问题召回归零 |
| **不使用** | 节、款项 | 不进检索条件 | 过度约束，召回塌陷 |

反例（真实存在于本语料）：

- 「离婚时房子怎么分」→ 先验指向婚姻家庭编，但真正相关的还有物权编的共有与登记规则。**硬过滤到婚姻家庭编，会漏掉一半依据。**
- 「房东不退押金」→ 押金不是法定术语，相关条文散落在租赁合同章与违约责任章。**硬过滤到某一章，等于提前赌答案。**
- 「《民法典》第577条怎么理解」→ 条号是用户显式给定的，必须走精确通道，不能被任何过滤条件挡掉。

当前实现：`app/retrieval/understanding.py` 输出编章先验（多标签），`hybrid.py` 只对 `status` 做硬过滤，编章以 `1.0 + 0.30×置信度` 加权，上限 1.30，保证先验压不过证据本身。

### 3.2 另一个被低估的点：口语 ≠ 法条用词

「噪音」对不上「噪声」，「房东」对不上「出租人」，「押金」在法典里根本没有对应术语。
词法层用一张受控同义词表补偿（`app/retrieval/bm25.py: QUERY_SYNONYMS`）。

**但同义扩展必须克制**：一开始把「押金」扩成「定金」，结果把用户引到定金罚则上——两者法律效果完全不同。这类错误比召回不足更危险，因为答案看起来很像对的。

### 3.3 检索诊断（可验证，不靠感觉）

```bash
python -m app.cli retrieval "房东不退押金怎么办？"
```

输出查询理解结果、每一路的排名、RRF 分数、元数据先验系数。调参和答辩都靠这张表说话，而不是「我觉得效果还行」。

---

## 四、当前状态

| 能力 | 状态 | 说明 |
|---|---|---|
| 语料结构化 | ✅ | 1260 条，编/分编/章/节/条完整，条号连续无缺号 |
| 中文条号互转 | ✅ | 第五百七十七条 ↔ 577，1260 条往返用例全通过 |
| BM25 词法检索 | ✅ | 法律术语词典 + 字二元组 + 条号精确通道 + 同义扩展 |
| 查询理解 | ✅ | 案由/编章多标签先验、显式条号、程序法信号 |
| 元数据治理 | ✅ | 硬过滤（时效）+ 软先验（编章加权）+ 检索诊断 |
| SQLite 存储 | ✅ | 条文元数据、建库信息、FTS5 |
| 向量检索 / 精排 | ✅ | NVIDIA `nemotron-3-embed-1b` + `nemotron-3.5-rerank-8b`，可用 `vector_backend/rerank_backend` 切回本地模型 |
| 受控循环 + 六门控 | ✅ | 正常交卷 / 门控降级 / 合法拒答 三出口 |
| 五步验收判定树 | ✅ | L2 条文号锚定、L1 数值锚定、时效守卫 |
| 轨迹日志 | ✅ | 一行一事件 JSON，可复算 |
| Web + SSE | ✅ | 过程事件推送 + 引用清单 |
| 用户端问答 | ✅ | Vue 3 单页：多轮会话、流式过程、引用展开 |
| 管理控制台 | ✅ | Vue 3 单页：概览 / 测试台 / 检索调试 / 语料 / 评测 / 轨迹 / 配置 |
| 多轮会话存储 | ✅ | SQLite `data/sessions.db`，最近 5 轮投影 |
| 真实模型接入 | ✅ | NVIDIA NIM：`nvidia/nemotron-3.5-bolt-e4b`（2026-10-27 由 deepseek-v4.1-flash 切换，见下） |
| 双模式对照 | ✅ | 固定流水线 vs Agent Loop，`scripts/compare_modes.py`，共用同一检索与验收层 |
| 调用链路追踪 | ✅ | trace / span / event 三层，`data/observability.db`，支持瀑布图下钻 |
| 外部接口 IO 记录 | ✅ | chat / embed / rerank 的请求体与响应体全量落库（脱敏 + 截断 + 向量摘要） |
| 指标看板 | ✅ | 请求量、通过率、P50/P95、Token、错误率、按小时趋势、模型维度 |
| 会话与问答记录 | ✅ | 会话正文（业务库）+ 链路状态（观测库）双源合并 |
| 身份与鉴权 | ✅ | 匿名 Cookie / 管理员 opaque token，端点三级分权，跨主体会话 404 |
| 审计日志 | ✅ | 登录、登出、配置变更、索引重载、越权拒绝，写入 `data/auth.db` |
| PII 脱敏 | ✅ | 手机号 / 身份证 / 银行卡 / 邮箱入模与落库前替换，标题同步 |
| 内容护栏 | ✅ | 输入：越狱、诱导违法、超长；输出：系统提示泄露、乱码、超长；命中 `status=blocked` |
| 款级子块索引 | ✅（负结论） | 已实现并完成消融（1312 块 / 1260 条）：R@10 −0.0095、MRR@10 −0.0015、gold 覆盖持平（MRR 差在小数点第四位，实质持平），长条文子集 R@10 −0.0278；可影响面被语料结构锁死（>180 字仅 54/1260 = 4.3%），且父条本就整条可召回。原假设「款级子块是当前最影响召回精度的一项」不成立，见 `reports/ablation-100.md` |

### 模型切换记录（2026-10-27）

`deepseek-ai/deepseek-v4.1-flash` 在当日连续两次实测中出现 **100 s+ 无响应**
（单次 chat completions 调用即超时，`timeout=100` 仍读不到响应体），
答辩现场不可接受，切至 `nvidia/nemotron-3.5-bolt-e4b`：

| 项 | deepseek-v4.1-flash | nemotron-3.5-bolt-e4b |
|---|---|---|
| 简单问答响应 | 100 s+ 超时 | 2.5 s |
| 带法条上下文作答 | — | 4.2 s |
| 端到端单题（含检索+验收） | 78 s（10-23 实测） | **26.7 s** |
| JSON 协议合规 | — | 稳定（`{"tool":...,"args":{...}}`） |
| 引用锚定 | — | 通过（`《民法典》第586条` 被 `STRICT_RE` 正确识别） |

切换同时下调了输出预算（`max_tokens` 16384→4096）与超时（120s→60s）。
这两个值原本是为 78 s 的长答案留的余量，换模型后不再需要；
**压 max_tokens 也是 10-23 评估里"收益最大、改动最小"的延迟优化项之一**。

---

## 五、快速开始

```bash
conda activate civil-qa

python -m app.cli ingest                    # 入库 + 建索引 + 建库
python -m app.cli stats                     # 语料统计
python -m app.cli retrieval "房东不退押金怎么办？"   # 检索诊断
python -m app.cli demo                      # 七类场景（离线，无需 API）
python -m app.cli ask "定金和订金有什么区别？"
pytest -q
```

### 启动 Web 应用

```bash
python -m app.cli serve      # http://127.0.0.1:8000
```

一键拉起问答与监控（推荐，含环境自检、建库、前端构建）：

```bash
python scripts/start_platform.py
```

- `/` 用户端问答（多轮对话、流式过程、引用可展开）
- `/admin/dashboard` 管理控制台（概览 / 测试台 / 检索调试 / 语料 / 评测 / 轨迹 / 配置）
- `/obs/overview` 监控平台（指标看板 / 调用链路 / 会话记录 / 外部调用）

### 前端开发与构建

```bash
cd web
npm install --registry=https://registry.npmmirror.com
npm run dev                  # 开发服务器 5173，自动代理 /api 到 8000

# 构建（必须用脚本：esbuild 在中文路径下会报 winapi error #5）
python scripts/build_web.py
```

> 构建脚本把源码镜像到 ASCII 临时目录再打包，产物回写 `web/dist`，源码位置不变。
> 这是 Windows 中文路径下 esbuild 的已知限制，不是工程配置问题。

接真实模型（NVIDIA NIM，统一 Bearer 鉴权）：

```bash
# 密钥只从环境变量读取，不写进代码与 config.yaml
export NVIDIA_API_KEY=nvapi-xxx
export CIVIL_QA_PROVIDER=openai
export CIVIL_QA_BASE_URL=https://integrate.api.nvidia.com/v1
export CIVIL_QA_MODEL=nvidia/nemotron-3.5-bolt-e4b
# 输出预算与上下文窗口是两件事：max_tokens 只约束输出，与窗口无关。
# 4096 足够 800 字答案；调大只会拉长单次生成耗时（实测长答案正是延迟主因）。
export CIVIL_QA_CONTEXT_WINDOW=128000
export CIVIL_QA_MAX_TOKENS=4096
```

也可以直接写 `.env`（已在 `.gitignore` 中）。环境变量优先于 `.env`，两者都缺时进入离线演示模式。

启用语义检索与精排（默认已启用，需先建索引用）：

```bash
# 一次 ingest 会把 embed 索引一并构建（1260 条 × 2048 维）
python -m app.cli ingest

# 临时退回 BM25-only（无网络或无额度时）
export CIVIL_QA_VECTOR=0 CIVIL_QA_RERANK=0
```

本地模型后端仍保留：`config.yaml` 里把 `vector_backend / rerank_backend` 改成 `local` 即可，
此时需 `pip install sentence-transformers`，不产生 API 调用。

---

## 六、监控管理平台

对齐 Langfuse / LangSmith 的核心抽象：**trace（一次请求） → span（请求内的一步） → event（离散事件）**。
差别在于本项目把「外部接口调用的输入输出」当作一等公民——每一次 `chat/completions`、
`embeddings`、`reranking` 的请求体与响应体都落库，可在页面上逐字查看，而不只是记一条耗时。

### 6.1 功能模块

| 页面 | 路由 | 对应能力 | 内容 |
|---|---|---|---|
| 指标看板 | `/obs/overview` | Langfuse Dashboard | 请求量 / 通过率 / P50·P95 延迟 / Token 用量 / 外部调用错误率、按小时趋势、状态分布、模型维度聚合、门控计数 |
| 调用链路 | `/obs/traces` | Traces 列表 | 按类型/状态/时间/关键词筛选，分页，行内耗时条形对比 |
| 链路详情 | `/obs/traces/:id` | Trace Detail | span 瀑布图（按时间轴定位）、每个 span 的输入输出 JSON、编排事件时间轴、最终答案与引用清单 |
| 会话记录 | `/obs/sessions` | Sessions | 会话列表 + 完整问答正文（复用会话库），每条助手消息可跳到对应链路 |
| 外部调用 | `/obs/calls` | Generations | 所有出网调用：类型、模型、端点、状态码、耗时、token 入/出、请求与响应全文，支持展开对比 |

### 6.2 数据记录范围

观测库 `data/observability.db`（三张表，独立于业务库）：

| 表 | 一行代表 | 关键字段 |
|---|---|---|
| `obs_traces` | 一次请求（一条问答、一次评测、一次独立外部调用） | `kind`(qa/chat/eval/external)、`status`、`session_id`、`question`、`answer`、`rounds`、`tokens_in/out`、`latency_ms`、`external_calls`、`errors`、`gate`、`checks` |
| `obs_spans` | 请求内的一步 | `type`(generation/embedding/rerank/retrieval/span)、`parent_id`、`depth`、`provider`、`model`、`endpoint`、`status_code`、`request`/`response`（JSON）、`request_chars`、`truncated`、`input_tokens/output_tokens` |
| `obs_events` | 编排层事件 | `event`(start/intent/decision/search/evidence_delta/verify/gate_triggered/blocked/final/nudge)、`seq`、`ts`、`payload` |

三类存储的分工：

| 存储 | 用途 | 是否可重建 |
|---|---|---|
| `logs/traces.jsonl` | 原始事实源，一行一事件，可复算 | 否（运行产物） |
| `data/observability.db` | 上面这张表，供查询与聚合 | 否，但可 `--prune` 清理 |
| `data/sessions.db` | 会话正文（用户问了什么、答了什么） | 否 |

**记录边界（三点必须写进论文的取舍）**：

1. **脱敏**：请求体里 `api_key / authorization / token / secret` 等整键名被替换为 `***`；按整键匹配，不做子串匹配（否则 `max_tokens` 会被误伤）。
2. **截断**：单条请求/响应默认上限 `observability.max_body_chars=20000`，超出即截断并置 `truncated=1`，页面上有「已截断」标记。
3. **向量摘要**：embedding 的响应是 2048 维浮点，单次调用就上 MB 且无排障价值，故只存「条数 / 维度 / 前 5 维 / usage」；其余类型（LLM、rerank）存全文。

### 6.3 与 QA 功能的集成方式

```
浏览器
  └─ FastAPI（单进程单端口）
       ├─ /api/*           问答与管理接口
       ├─ /api/monitor/*   监控接口
       └─ SPA              /  /admin/*  /obs/*
              │
              ▼
        Engine.run ── 开根 trace（kind=chat|qa|eval）
          ├─ 编排事件 ── Tracer.event ── 双写 obs_events（JSONL 仍是事实源）
          ├─ 检索     ── Retriever.search ── 检索 span（查询 + 命中 + 分数）
          └─ 外部调用 ── OpenAIDriver.decide / NvidiaClient._post
                         （唯一出网收口，自动记录请求体/响应体/状态码/token）
```

四个集成决策：

1. **同进程同端口**，不做独立监控服务：避免跨服务鉴权、时钟偏差与「监控挂了影响问答」的反向依赖。
2. **根 trace 收口在 `Engine.run`**：命令行 `ask`、`/api/ask`、`/api/chat`、评测跑分全部自动覆盖，调用方无需传参。
3. **上下文用 `contextvars` 传播**，不给 Driver / 客户端加 `trace_id` 参数——观测需求不该焊进业务签名。线程边界（如 embedding 分批并发）拿不到上下文时，外部调用自建 `external` 独立 trace，保证「所有外部调用都有记录」在进程级成立。
4. **观测是旁路**：任何写入异常都被吞掉并退化为 no-op；`CIVIL_QA_OBS=0` 或 `observability.enabled=false` 可整体关闭，问答行为不变。

### 6.4 脚本的用途与执行顺序

| 脚本 | 用途 | 何时用 |
|---|---|---|
| `scripts/init_obs_db.py` | 建表（幂等）+ 结构校验 + 过期数据清理 | 首次部署、改表结构后、定期清理 |
| `scripts/start_platform.py` | 一键拉起问答 + 监控 | 日常启动、答辩演示 |

```bash
# 1) 初始化观测库（幂等，可反复执行）
python scripts/init_obs_db.py --check

# 2) 一键启动（内部顺序：依赖自检 → 观测库 → 语料索引 → 前端产物 → 端口检查 → uvicorn）
python scripts/start_platform.py

# 其它常用参数
python scripts/start_platform.py --port 8080 --build   # 换端口并强制重建前端
python scripts/start_platform.py --offline             # 断网演示：关闭向量与精排
python scripts/start_platform.py --no-obs              # 关闭观测层，只跑问答
python scripts/start_platform.py --ingest              # 首次运行自动建语料索引

# 维护
python scripts/init_obs_db.py --prune 30 --vacuum      # 清理 30 天前观测数据并压缩
python scripts/init_obs_db.py --reset --yes            # 重建观测库（会清空链路，不动会话库）
```

启动脚本之所以不只 `uvicorn.run`：前端产物缺失、索引缺失、端口占用这三件事，
在答辩现场表现为「页面白屏 / 检索为空 / 启动报错」，提前一步检查比事后排查便宜得多。

---

## 七、目录结构

```
app/
├── corpus/          # 语料层
│   ├── cn_number.py     # 中文数字 ↔ 阿拉伯数字（锚定的地基）
│   ├── parser.py        # 编/分编/章/节/条 结构化
│   └── db.py            # SQLite 元数据与 FTS5
├── retrieval/       # 检索层
│   ├── understanding.py # 查询理解：编章先验 / 显式条号
│   ├── bm25.py          # 词法检索 + 同义扩展 + 条号加成
│   ├── vector.py        # 向量检索（可选）
│   ├── rerank.py        # cross-encoder 精排（可选）
│   └── hybrid.py        # RRF 融合 + 元数据治理 + 诊断
├── loop/            # 编排层
│   ├── gates.py         # 六道资源门控
│   ├── protocol.py      # 工具白名单 + 提示词 + 决策解析
│   ├── driver.py        # OpenAI 兼容 / 脚本化假模型
│   ├── evidence.py      # 跨轮累计的证据池
│   ├── engine.py        # 主循环
│   └── trace.py         # 一行一事件轨迹
├── verify/          # 验收层
│   ├── anchor.py        # L2 条文号锚定 + L1 数值锚定
│   ├── repeal.py        # 时效守卫（废止法映射）
│   └── verdict.py       # 五步判定树
├── chat/            # 会话层
│   └── store.py         # 多轮会话存储（SQLite，含 owner_id 归属）
├── auth/            # 身份层
│   ├── store.py         # 用户 / 管理员令牌 / 审计（SQLite，WAL）
│   └── deps.py          # Cookie 名、AuthStore 单例、require_owner / require_admin
├── security/        # 安全规则层
│   └── pii.py           # 手机号 / 身份证 / 银行卡 / 邮箱脱敏
├── observe/         # 观测层（旁路，写失败自动降级）
│   ├── store.py         # 观测库 schema + 写入 + 聚合（trace/span/event）
│   ├── context.py       # contextvars 传播 + trace/span 上下文管理器
│   └── recorder.py      # 外部接口调用记录（脱敏 / 截断 / 向量摘要）
└── api/             # 服务层
    ├── runtime.py       # 配置 / 检索器 / 会话库 / Engine 的共享单例
    ├── public.py        # 公开端点：健康检查、条文详情
    ├── auth.py          # 登录 / 登出 / 当前用户
    ├── chat.py          # 用户端多轮问答（含 PII 接线）
    ├── admin.py         # 管理接口：语料 / 检索 / 评测 / 轨迹 / 配置
    ├── monitor.py       # 监控接口：链路 / 外部调用 / 会话 / 指标
    └── server.py        # 身份中间件 + 路由挂载 + SPA 托管

web/                 # Vue 3 前端（Vite）
├── src/views/
│   ├── Chat.vue         # 用户端问答
│   ├── Login.vue        # 管理员登录
│   ├── Dashboard.vue    # 管理端概览
│   ├── Bench.vue        # 问答测试台（异常场景）
│   ├── Retrieval.vue    # 检索调试
│   ├── Corpus.vue       # 语料浏览
│   ├── Eval.vue         # 评测集
│   ├── Traces.vue       # 运行轨迹
│   ├── Settings.vue     # 参数配置
│   ├── ObsOverview.vue  # 监控：指标看板
│   ├── ObsTraces.vue    # 监控：调用链路列表
│   ├── ObsTraceDetail.vue # 监控：链路详情（瀑布 + IO + 事件）
│   ├── ObsSessions.vue  # 监控：会话与问答记录
│   └── ObsCalls.vue     # 监控：外部接口调用记录
└── dist/              # 构建产物（随仓库提交，便于直接运行）

scripts/
├── build_web.py         # 前端构建（绕开中文路径下的 esbuild 限制）
├── init_obs_db.py       # 观测库初始化 / 校验 / 清理
└── start_platform.py    # 一键拉起问答 + 监控
data/
├── sessions.db          # 会话正文
└── observability.db     # 观测数据（可清理，不影响会话）
```

---

## 八、关键设计决策

**1. 引用 ID 用 `《民法典》#第577条` 而不是哈希。**
验收可机器校验条号存在性，前端可直接跳转原文，答辩可解释性最好。

**2. L2 条文号锚定区分三种形态，只锚定第一种。**
- 外部引用断言「《民法典》第577条规定…」→ 严格锚定
- 条文内部转引「依照本法第五百零九条…」→ 豁免（原文内容，不是模型主张）
- 泛指「根据合同编相关规定」→ 不触发

**3. 动作指纹 = 查询归一 + 结果集签名。**
只比对查询串会漏判：模型换个同义词，字符串不同但检索结果完全一致。

**4. 编章先验绝不升级为硬过滤。**
硬过滤的前提是「判断错了也知道自己错了」，而案由判断没有这个性质。

---

## 九、与开题方案的差异（需在论文中说明）

| 项 | 开题报告 | 本实现 | 原因 |
|---|---|---|---|
| 驱动协议 | Function Calling 主、JSON 降级 | 双通道：默认 JSON，`CIVIL_QA_FC=1` 走 FC 主、失败自动降级回 JSON | 两条通道共用同一工具白名单（`protocol.TOOLS` 同源生成 schema）。**2026-11-15 实测**：FC 代码路径可通（最小提示词、`tool_choice=required` 都能拿到 `submit_plan` 的 `tool_calls`），但 v5/v6 提示词 + `tool_choice=auto` 的真实链路 38/38 次决策无 `tool_calls`（`fc_ok=0`）；`required` 能归零非法率却使 13/13 题 `give_up`，故默认 `auto`。见 `reports/FC诊断-2026-11-15.md`、`reports/FC冒烟-2026-11-15.md` |
| 计划内检索 | 并行代执行 | 顺序执行 | 并行引入结果顺序不确定性，影响可复现性 |
| 语料范围 | 民法典 + 酌情纳入单行法 | 民法典 1260 条 + 10 部单行法 1428 条 = **2688 条 / 11 部法**（6 部必做 931 条 + 4 部加做 497 条，均已登记并出题） | 登记表在 `app/corpus/parser.py: STATUTE_SOURCES`；共享索引已统一重建（2688 条、vectors 2688×2048、chunks 2859 块），见 `reports/扩语料-2026-11-14.md`、`reports/扩语料-加做4部-2026-11-15.md` |
| 门控触发后 | 输出引导话术 | 降级 + 附「已检索条文」清单 | 把失败也变成可核对的信息 |
| 元数据过滤 | 未展开 | 硬过滤 / 软先验两级 | 编章硬过滤会破坏跨编召回 |

---

## 十、身份与安全

系统从「单机演示」升级为「有主体边界」的服务，算法层零改动。

| 能力 | 实现 |
|---|---|
| 匿名身份 | `HttpOnly` Cookie `civilqa_owner`，会话按浏览器隔离；换浏览器看不到别人的会话 |
| 管理员登录 | `/admin/login`，opaque token（库里只存 `sha256`），`scrypt` 密码哈希，8 小时有效 |
| 端点分级 | 公开：`/api/health`、`/api/article`；用户：`/api/chat/*`；管理：其余全部 + `/api/monitor/*` |
| 归属校验 | 跨主体带他人 `session_id` 一律 404（不泄露存在性）；列表接口只返回自己的会话 |
| 审计 | 登录成功/失败、登出、配置变更、索引重载、越权拒绝；同 IP 同路径 60 秒去重 |
| PII | 手机号/身份证/银行卡/邮箱在入模前与落库前脱敏，会话标题同样脱敏；身份证过 mod 11-2 校验位，避免把 18 位卡号误判 |

**初始管理员凭证**

- 优先读 `CIVIL_QA_ADMIN_PASSWORD`；
- 未设置时首次启动随机生成，写入 `data/bootstrap_admin.txt`（权限 600，已加入 `.gitignore`）并打印一次；
- 账号名由 `CIVIL_QA_ADMIN_USER` 或 `config.yaml` 的 `auth.bootstrap_user` 决定。

**开关**

```bash
export CIVIL_QA_AUTH=0        # 关闭鉴权，仅用于单机离线演示
export CIVIL_QA_MASK_PII=0    # 关闭 PII 脱敏（调试用，不建议）
```

> 设计取舍：用 opaque token + 数据库会话而非 JWT，因为本系统只有一个后端消费令牌，且需要「登出即失效、禁用账号立即生效」；JWT 的无状态优势用不上，撤销还得再引入黑名单。SSE 鉴权走 Cookie，因为 `EventSource` 无法附加请求头。

> PII 只做确定性格式：姓名需要 NER，正则会把「本人」「相对人」误判，破坏法律语义，因此姓名的处理放在提示词层（要求不复述当事人身份）。

---

## 十一、下一步（按收益排序）

1. **在 `parse_decision` 里补一条「JSON 内多余闭合符号」的补救**：11-15 取证推翻原假设——非法输出的 `raw_head` 尾部清一色是模型在正确闭合后又多写 `]` 或 `}`（13 题子集上非法率 31.58%/35.00%，远高于历史 5.00%），**不是「四条查询写满」**。现有补救只覆盖「JSON 后跟自然语言」，抓不到「JSON 内部多闭合」；这是最小改动、可直接降低非法率的一步
2. **multi 第 2 轮的上下文注入**：逐轮诊断实测 5/5 题第 1 轮 pass、第 2 轮全 degraded（同一 column 连续 3 次），已有 `raw_head` 可精确定位字符
3. **引用选择策略**：**两次独立测量已判定为负结论，不再列为下一步**。①线上代理判据最好一档 4/53 = 7.5%、非 gold 占 92.5%（`reports/引用选择-2026-11-14.md`）；②「论证维度清单」v7 实测 `gold_cover_rate` −0.1538、`citation_recall` −0.1528、`completion_rate` −0.1539，仅 `citation_precision` +0.0567（引得更少所以更准的假性改善），见 `reports/引用选择-维度清单-2026-11-15.md`。代码保留但 `CIVIL_QA_CITATION_SELECT` 默认关。论文按方法论结论写：在线性预算内自动补引无法同时抬高 `citation_precision` 与 `gold_cover`
4. **关联扩展检索（二跳）**：已落地（`app/retrieval/expand.py`），`CIVIL_QA_EXPAND=0` 为默认。三次独立测量：单法口径 30 题 MRR@10 0.8077→0.7981（−0.0096，降幅全部由 T46 单题造成）；**多法口径三项全升**——2191 条 88 题 R@10 0.7263→0.7396、MRR 0.7744→0.7775、cover 0.4773→0.5000；2688 条 88 题 recall@10 +0.0094 / full_cover@10 +0.0113（逐题升 3 / 降 1 / 不变 84）。**但不得写「每类都升」**：multi 类 R@10 0.7167→0.7000、cover 0.45→0.40 为降。C 组 51 条缺失 gold 里只有 1 条被补进候选池——「二跳把关联条送进了池子，但没送到它缺的那一条上」。见 `reports/二跳扩展-2026-11-14.md`
5. **扩语料**：已落地 11 部法 2688 条（民法典 1260 + 10 部单行法 1428，其中 4 部加做 497 条已登记 `STATUTE_SOURCES` 并各出 2 题），逐部「首条=1、末条=应有条数、缺号 0、重号 0」自检通过；民法典 1260 条零回归（id/编章/节/正文逐元素比对）。共享索引已统一重建（2688 条、vectors 2688×2048、chunks 2859 块）。跨法实测：T77 类「拖欠工资能否依民法典起诉」top1《劳动合同法》#第30条（民法典 0 命中）、T88→《个人信息保护法》#第66条、T79→top10 全《公司法》；8 道加做题作答层真跑 completion 0.7500 / gold_cover 0.6250（选择效应样本，**不可与主集 0.200 比较**），但该批非法率 25% 需一并写。见 `reports/扩语料-2026-11-14.md`、`reports/扩语料-加做4部-作答层-2026-11-15.md`
6. **Function Calling 驱动**：**13 题批级对照已做完，结论是「通道可通但当前链路未触发」**。A 组（纯 JSON）`json_path_invalid` 2/40 = 5.00%；B 组（FC）`fc_ok = 0`，38/38 次决策全无 `tool_calls`（subtype 全为 `no_tool_calls`），降级回 JSON 后非法 4/38 = 10.53%。根因已用五个请求定死：v1–v6 提示词正文都含「每次只输出一个 JSON 对象」，`tool_choice=auto` 下模型把决策写成 JSON 文本；改成 `required` 能归零非法率但使 13/13 题 `give_up`、token 涨到 239,287，故默认回退 `auto`。**剩余工作**：做一个去掉 JSON-only 约束的提示词版本（实验已证 53 字符最小提示词 + `auto` 能稳定拿到 `tool_calls`），需独立预注册与对照。见 `reports/FC诊断-2026-11-15.md`、`reports/FC冒烟-2026-11-15.md`

已闭合（不再列为下一步）：款级子块索引（已消融，负结论，R@10 −0.0095 / MRR −0.0015 实质持平）；检索层消融正式跑批（R1–R5 100 题主表 + 同健康态关组件对照，见 `reports/ablation-100.md` 与 `reports/component-ablation.md`）；质量基线（`data/eval/baseline.quality.json` 已建：kind=quality / n=100 / v5 / 指纹 6337726c / gen_model=nvidia/nemotron-3.5-bolt-e4b，`data/eval/baseline.json` 的 structural 基线未改动）；固定流水线基线（`app/loop/pipeline.py`）与双模式对照脚本（`scripts/compare_modes.py`，跑批仍 hold）。

> 口径说明：两处产物对「只漏 1 条 gold」40 题的分桶不同（`docs/specs/2026-11-07-P1交付总结.md` §四为 19/1/20，`docs/specs/2026-11-07-会话终验报告.md` §七按 top-3、top-4~10、top-11~20、未进 top-20 记为 9/6/2/23），引用具体数字时须写明所依据的产物与分桶口径，见 `docs/specs/文档口径对齐-2026-11-14.md`。

---

## 十二、免责声明

本系统仅依据公开法条文本做检索与说明，输出不构成法律意见。涉及具体权益的重大事项，请咨询执业律师。
