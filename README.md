# 基于 Agent Loop 与 RAG 的民事法律智能问答系统

> 模型只保留「规划检索」与「提交答案」两项权力。
> 何时停机、答案是否合格、引用是否可信 —— 全部由确定性代码判定。

![Python](https://img.shields.io/badge/Python-3.11-3776AB?style=flat-square)
![FastAPI](https://img.shields.io/badge/FastAPI-0.110+-009688?style=flat-square)
![Vue](https://img.shields.io/badge/Vue-3.5-42b883?style=flat-square)
![Tests](https://img.shields.io/badge/tests-2914%20passed-brightgreen?style=flat-square)
![Corpus](https://img.shields.io/badge/corpus-3154%20articles%20%C2%B7%2024%20laws-8a4b2a?style=flat-square)

![问答页](assets/screenshot-chat.png)

---

## 目录

- [一、这是什么](#一这是什么)
- [二、一眼看懂的系统结构](#二一眼看懂的系统结构)
- [三、一次问答到底怎么走](#三一次问答到底怎么走)
- [四、界面](#四界面)
- [五、技术选型](#五技术选型)
- [六、语料与数据存法](#六语料与数据存法)
- [七、为什么能精准命中法条](#七为什么能精准命中法条)
- [八、当前状态（含负结论）](#八当前状态含负结论)
- [九、快速开始](#九快速开始)
- [十、监控管理平台](#十监控管理平台)
- [十一、目录结构](#十一目录结构)
- [十二、关键设计决策](#十二关键设计决策)
- [十三、与开题方案的差异](#十三与开题方案的差异)
- [十四、身份与安全](#十四身份与安全)
- [十五、已知限制](#十五已知限制)
- [十六、下一步（按收益排序）](#十六下一步按收益排序)
- [十七、免责声明](#十七免责声明)

---

## 一、这是什么

一个面向普通人的**民事法律问答系统**。用户用日常口语描述遇到的麻烦（「房东不退押金怎么办？」），系统检索现行有效法条、生成带引用的回答，并把每一处引用都落到具体条文上供核对。

它要回答的不是「怎么把大模型接进法律场景」，而是一个更具体的问题：

> **当模型可能编造条号、可能提前收工、可能自我宣布「答案没问题」时，控制权应该放在哪里？**

本项目的答案是：**把判定权从模型手里拿走**。模型只能提议检索、提交答案这两件事；是否停机、答案是否合格、引用是否真实存在于证据池，由可逐行解释的 Python 代码判断。这也是本项目不使用 LangGraph / AutoGen 的原因 —— 框架封装掉的恰恰是这道题要论证的部分。

**三种结局都必须是可解释的**：正常交卷 / 门控降级（说明为什么停，并附已检索到的条文）/ 合法拒答（超出民事法律范围，或确实查不到可靠依据）。宁可说「查不到依据」，也不编一个条号。

---

## 二、一眼看懂的系统结构

![系统总览](assets/architecture.svg)

读图要点：

| 层 | 位置 | 决定什么 |
|---|---|---|
| 受控循环 | `app/loop/` | 模型每轮只能输出一个决策；停机由六道门控判定，不由模型宣布 |
| 检索管线 | `app/retrieval/` | 查询理解 → 多路召回 → 元数据治理 → 融合精排 → 证据池回填 |
| 验收层 | `app/verify/` | 条号是否真实存在、数值是否可核、依据是否已废止 |
| 语料底座 | `app/corpus/` | 编/分编/章/节/条结构化，条号互转，SQLite + FTS5 |
| 观测层 | `app/observe/` | 旁路记录，写失败自动降级为 no-op，不影响问答 |

---

## 三、一次问答到底怎么走

![问答时序](assets/loop-timeline.svg)

图中浅色块是模型的输出（**可错、可被拒**），深色块是确定性代码（**判定权所在**），右侧是每一步落下的记录。

一次典型问答的事件流：

```
start → intent → decision → search → evidence_delta → decision
      → verify → （未通过则回到 decision）→ final
```

三个关键的不变量：

1. **模型不能自己说「够了」**。停机的六个理由写在 `app/loop/gates.py`：轮次、挂钟时间、行动预算、重复指纹、无进展、验收重试。
2. **模型不能自己说「对了」**。验收在 `app/verify/verdict.py` 里做，判定结果直接决定能否交卷。
3. **引用必须在证据池内**。池子外的条号无法出现在最终答案的引用清单里 —— 这是防止编造条号的最后一道闸。

---

## 四、界面

### 4.1 用户端问答

打开即用，不需要登录、不需要懂术语。多轮对话、流式过程事件、引用清单可逐条展开核对原文。

![问答页](assets/screenshot-chat.png)

答案里的每一处 `《民法典》第577条` 都可点开，直接读库内的条文全文 —— 用户不必相信系统，可以自己核对。

### 4.2 管理控制台

面向「维护这台系统的人」：法条收录、作答质量、检索调试、逐条核对。

![管理控制台总览](assets/screenshot-console.png)

法条浏览支持按编筛选、全文/条号检索，每条显示正文摘要、字数与时效状态：

![法条浏览](assets/screenshot-corpus.png)

### 4.3 监控平台

对齐 Langfuse / LangSmith 的核心抽象：**trace（一次请求）→ span（请求内的一步）→ event（离散事件）**，差别是把外部接口调用的输入输出当作一等公民。

![运行概况](assets/screenshot-monitor.png)

每次作答可下钻到完整链路：耗时、轮次、外部调用次数、Token，以及最终答案与引用清单。

![作答详情](assets/screenshot-trace.png)

会话正文（业务库）与链路状态（观测库）双源合并展示：

![会话记录](assets/screenshot-sessions.png)

所有出网调用（chat / embeddings / reranking）的请求体与响应体全量落库，脱敏、截断后可在页面上逐字查看：

![模型调用](assets/screenshot-calls.png)

---

## 五、技术选型

| 层 | 选型 | 为什么是它 |
|---|---|---|
| 语言 / 服务 | Python 3.11 · FastAPI · asyncio · SSE | 流式推送检索与作答过程，答辩可现场演示 |
| 编排 | **自研受控循环**（不用 LangGraph / AutoGen） | 门控、验收、回填必须是可逐行解释的代码；框架会把控制权藏进抽象里，论文无法展开 |
| 词法检索 | jieba + BM25（法律术语词典、字二元组、条号精确通道） | 条号、罪名、术语这类精确匹配，向量做不好 |
| 语义检索 | NVIDIA `nemotron-3.5-embed-1b`（2048 维，passage / query 双输入类型） | 口语与法条措辞差异大，纯词法必漏 |
| 融合 | RRF（Reciprocal Rank Fusion） | 不依赖两路分数量纲，工程上最稳 |
| 精排 | NVIDIA `nemotron-3.5-rerank-8b`（retrieval 端点） | 召回负责不漏，精排负责排准；条文措辞高度相似时是决定性的一层 |
| 作答模型 | NVIDIA `nemotron-3-ultra-550b-a55b`（关闭思考段） | 见 §8.1 的模型切换记录 |
| 结构化存储 | SQLite（条文元数据 / 会话 / 评测 / 观测） | 零外部服务、断网可演示、元数据过滤可用 SQL 验证 |
| 索引文件 | JSONL（条文）+ pickle（BM25）+ npz（向量） | 可重建、可 diff、可审计 |
| 可观测 | 一行一事件 JSONL 轨迹 | 每次运行可复算，实验章的数据来源 |
| 前端 | Vue 3 + Vite（`web/`） | 三个入口共用一个 SPA 产物，路由懒加载 |

---

## 六、语料与数据存法

### 6.1 语料构成（实测：`data/index/articles.jsonl` 共 3154 行 / 24 部）

| 类别 | 部数 | 条数 | 说明 |
|---|---|---|---|
| 《中华人民共和国民法典》 | 1 | **1260** | 7 编 1260 条，2021-01-01 施行，条号连续无缺号 |
| 民事单行法 | 10 | **1428** | 劳动合同法 98、消费者权益保护法 63、道路交通安全法 124、民事诉讼法 306、公司法 266、保险法 185、企业破产法 136、合伙企业法 109、著作权法 67、个人信息保护法 74 |
| 司法解释 | 13 | **466** | 合同编通则、婚姻家庭编（一 / 二）、继承编、担保制度、侵权责任编、时间效力、民间借贷、人身损害赔偿、城镇房屋租赁、建筑物区分所有权、人脸识别、涉彩礼 |
| **合计** | **24** | **3154** | 逐部做过「首条=1、末条=应有条数、缺号 0、重号 0」自检 |

登记表在 `app/corpus/parser.py::STATUTE_SOURCES`；原始语料以 Markdown 入库（`data/raw/`，可复现的前提），索引可由 `python -m app.cli ingest` 重建，不入库。

### 6.2 条文主表（SQLite `data/index/corpus.db`）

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

三个索引：`article_no`（条号精确查询）、`(part, chapter)`（编章过滤）、`status`（时效过滤）。另有 `articles_fts`（FTS5 trigram）作为第二路词法召回。

**为什么不是一个「大 JSON」**：元数据过滤本质是结构化查询，用 SQL 才能验证「过滤条件到底排除了哪些条」；JSON 遍历既慢又不可审计。

### 6.3 索引文件

| 文件 | 内容 | 是否入库 |
|---|---|---|
| `data/index/articles.jsonl` | 条文全量，一行一条 | 可重建，不入库 |
| `data/index/bm25.pkl` | 分词后的倒排统计 | 可重建，不入库 |
| `data/index/vectors.npz` | 条文向量矩阵 + id 映射 | 可重建，不入库 |
| `data/raw/**` | 原始语料 | **入库**（可复现的前提） |
| `logs/traces.jsonl` | 运行轨迹 | 不入库 |

---

## 七、为什么能精准命中法条

单靠「向量相似度」或「BM25」都不够。真正的精度来自四级管线：

```
问题
 ├─ ① 查询理解：超范围拦截 → 案由/编章识别 → 口语-法言法语归一 → 显式条号抽取
 ├─ ② 多路召回：BM25(词法) + Dense(语义) + 条号通道(精确)
 ├─ ③ 元数据治理：硬过滤(时效/版本) + 软先验(编章加权)
 ├─ ④ 融合与精排：RRF → cross-encoder → top-k
 └─ ⑤ 条文扩展：款级子块命中 → 回填父条全文（用于作答与引用）
```

### 7.1 元数据过滤：能，但必须分三种用法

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

### 7.2 另一个被低估的点：口语 ≠ 法条用词

「噪音」对不上「噪声」，「房东」对不上「出租人」，「押金」在法典里根本没有对应术语。词法层用一张受控同义词表补偿（`app/retrieval/bm25.py: QUERY_SYNONYMS`）。

**但同义扩展必须克制**：一开始把「押金」扩成「定金」，结果把用户引到定金罚则上 —— 两者法律效果完全不同。这类错误比召回不足更危险，因为答案看起来很像对的。

### 7.3 检索诊断（可验证，不靠感觉）

```bash
python -m app.cli retrieval "房东不退押金怎么办？"
```

输出查询理解结果、每一路的排名、RRF 分数、元数据先验系数。调参和答辩都靠这张表说话，而不是「我觉得效果还行」。

---

## 八、当前状态（含负结论）

> 状态列只填**实测结论**：✅ 已实现且实测有效；✅（负结论）已实现、完成消融但收益为负或为零；❌ 未做。

| 能力 | 状态 | 说明 |
|---|---|---|
| 语料结构化 | ✅ | 24 部法 3154 条，编/分编/章/节/条完整；民法典 1260 条零回归 |
| 中文条号互转 | ✅ | 第五百七十七条 ↔ 577，1260 条往返用例全通过 |
| BM25 词法检索 | ✅ | 法律术语词典 + 字二元组 + 条号精确通道 + 同义扩展 |
| 查询理解 | ✅ | 案由/编章多标签先验、显式条号、程序法信号 |
| 元数据治理 | ✅ | 硬过滤（时效）+ 软先验（编章加权）+ 检索诊断 |
| SQLite 存储 | ✅ | 条文元数据、建库信息、FTS5 |
| 向量检索 / 精排 | ✅ | `nemotron-3.5-embed-1b` + `nemotron-3.5-rerank-8b`，可用 `vector_backend / rerank_backend` 切回本地模型 |
| 受控循环 + 六门控 | ✅ | 正常交卷 / 门控降级 / 合法拒答 三出口 |
| 五步验收判定树 | ✅ | L2 条文号锚定、L1 数值锚定、时效守卫 |
| 轨迹日志 | ✅ | 一行一事件 JSON，可复算 |
| Web + SSE | ✅ | 过程事件推送 + 引用清单 |
| 用户端问答 | ✅ | Vue 3 单页：多轮会话、流式过程、引用展开 |
| 管理控制台 | ✅ | 概览 / 单次作答 / 法条检索 / 法条浏览 / 评测 / 作答记录 / 参数 / 模型密钥 |
| 多轮会话存储 | ✅ | SQLite `data/sessions.db`，最近 5 轮投影 |
| 真实模型接入 | ✅ | NVIDIA NIM `nvidia/nemotron-3-ultra-550b-a55b`（见 §8.1） |
| 双模式对照 | ✅ | 固定流水线 vs Agent Loop，`scripts/compare_modes.py`，共用同一检索与验收层 |
| 调用链路追踪 | ✅ | trace / span / event 三层，`data/observability.db`，支持瀑布图下钻 |
| 外部接口 IO 记录 | ✅ | chat / embed / rerank 的请求体与响应体全量落库（脱敏 + 截断 + 向量摘要） |
| 指标看板 | ✅ | 请求量、通过率、P50/P95、Token、错误率、按小时趋势、模型维度 |
| 身份与鉴权 | ✅ | 匿名 Cookie / opaque token 登录，端点三级分权，跨主体会话 404 |
| 审计日志 | ✅ | 登录、登出、配置变更、索引重载、越权拒绝，写入 `data/auth.db` |
| PII 脱敏 | ✅ | 手机号 / 身份证 / 银行卡 / 邮箱入模与落库前替换，标题同步 |
| 内容护栏 | ✅ | 输入：越狱、诱导违法、超长；输出：系统提示泄露、乱码、超长；命中 `status=blocked` |
| 款级子块索引 | ✅（负结论） | 已实现并完成消融（1312 块 / 1260 条）：R@10 −0.0095、MRR@10 −0.0015（实质持平），长条文子集 R@10 −0.0278。可影响面被语料结构锁死（>180 字仅 54/1260 = 4.3%）。原假设「款级子块是当前最影响召回精度的一项」不成立 |
| 引用自动补引 | ✅（负结论） | 两次独立测量均判负：线上代理判据最好一档仅 4/53 = 7.5%；维度清单版 `gold_cover_rate` −0.1538、`citation_recall` −0.1528。代码保留，`CIVIL_QA_CITATION_SELECT` 默认关 |
| Function Calling 主通道 | ✅（负结论） | 通道可通（最小提示词 + `tool_choice=required` 能拿到 `tool_calls`），但 v5/v6 提示词 + `auto` 下 38/38 次决策无 `tool_calls`；改 `required` 虽归零非法率却使 13/13 题 `give_up`。故默认仍走 JSON 主通道 |
| 关联扩展检索（二跳） | ✅（条件收益） | 已落地，`CIVIL_QA_EXPAND=0` 为默认。多法口径三项全升（R@10 +0.0133 / MRR +0.0031 / cover +0.0227），但 multi 类 R@10 0.7167→0.7000 为降 —— **不得写「每类都升」** |

### 8.1 模型切换记录

| 日期 | 从 | 到 | 原因（实测） |
|---|---|---|---|
| 2026-10-27 | `deepseek-v4.1-flash` | `nemotron-3.5-bolt-e4b` | 前者连续两次 **100 s+ 无响应**（`timeout=100` 仍读不到响应体），答辩不可接受；后者 2.5–4.2 s 返回、JSON 合法、中文准确 |
| 2026-12-14 | `nemotron-3.5-bolt-e4b` | `nemotron-3-ultra-550b-a55b` | 前者在上游转为 DEGRADED，所有调用恒返回 `HTTP 400 DEGRADED function cannot be invoked`（直接请求「你好」即可复现，与本仓库代码无关）；命中熔断后问答会降级为「模型服务暂时不可用」 |

`ultra-550b-a55b` 是推理型模型，返回体除 `content` 还有 `reasoning_content`，后者同样消耗挂钟时间（不做处理时 3 轮问答 295 s，逼近 `wall_time_s=300`，实测出现过 370.9 s 触发 `gate=wall_time` 的降级）。因此 `config.yaml` 里显式关闭思考段（`disable_thinking: true` + `chat_template_kwargs`）—— 同一请求 content 不变、reasoning 归零、2.5 s → 1.2 s。`reasoning_effort: low` 在该端点无效（实测 reasoning 仍 197–1113 字符）。

同时把输出预算从 16384 下调到 4096、超时从 120 s 下调到 60 s：这两个值原本是为 78 s 的长答案留的余量，压 `max_tokens` 也是评估中「收益最大、改动最小」的延迟优化项之一。

---

## 九、快速开始

### 9.1 环境

```bash
conda activate civil-qa          # Python 3.11
# 或直接指定解释器：D:/ProgramData/anaconda3/envs/civil-qa/python.exe
pip install -r requirements.txt -c constraints.txt
```

`requirements.txt` 是运行时依赖的事实源，`constraints.txt` 是已验证的精确版本组合。**缺了 `-c` 会解析到未验证的新版本**（starlette 与 fastapi 的耦合、numpy 2.x 与 1.x 的差异都足以让现场演示变成白屏）。

### 9.2 建库与自检

```bash
python -m app.cli ingest                    # 入库 + 建索引 + 建库（含向量）
python -m app.cli stats                     # 语料统计（应输出 3154 条 / 24 部）
python -m app.cli retrieval "房东不退押金怎么办？"   # 检索诊断
python -m app.cli demo                      # 七类场景（离线，无需 API）
python -m app.cli ask "定金和订金有什么区别？"
```

> ⚠️ `ingest` 会重建 `data/index/`。若该目录正被其他实验共用，请先改 `config.yaml` 的 `corpus.index_dir` 指向临时目录再跑。

### 9.3 质量门

```bash
python -m ruff check .                      # All checks passed!
python -m pytest -o addopts="" -q           # 2914 passed（离线）
```

`-o addopts=""` 用来抵消 `pyproject.toml` 里的 `-q`，否则 `-qq` 会吞掉汇总行。测试全部离线：`tests/conftest.py` 注入 `CIVIL_QA_OFFLINE=1`、`CIVIL_QA_PROVIDER=fake`、`CIVIL_QA_OBS=0`、`CIVIL_QA_GUARD=0`，不会出网。

### 9.4 启动

```bash
python scripts/start_platform.py            # 一键：依赖自检 → 观测库 → 索引 → 前端产物 → 端口检查 → uvicorn
python -m app.cli serve                     # 只起服务：http://127.0.0.1:8000
```

| 路由 | 页面 | 是否需要登录 |
|---|---|---|
| `/` | 用户端问答 | 否 |
| `/admin/dashboard` | 管理控制台 | 是 |
| `/obs/overview` | 监控平台 | 是（`monitor.read`） |

其它常用参数：

```bash
python scripts/start_platform.py --port 8080 --build   # 换端口并强制重建前端
python scripts/start_platform.py --offline             # 断网演示：关闭向量与精排
python scripts/start_platform.py --no-obs              # 关闭观测层，只跑问答
python scripts/start_platform.py --ingest              # 索引缺失时自动建库
```

### 9.5 前端开发与构建

```bash
cd web
npm install --registry=https://registry.npmmirror.com
npm run dev                  # 5173，自动代理 /api → 8000

python scripts/build_web.py  # 构建必须走脚本：esbuild 在中文路径下会报 winapi error #5
```

> 构建脚本把源码镜像到 ASCII 临时目录再打包，产物回写 `web/dist`，源码位置不变。这是 Windows 中文路径下 esbuild 的已知限制，不是工程配置问题。

### 9.6 接真实模型

密钥只从环境变量或 `.env`（已 gitignore）读取，**不写进代码、不写进 `config.yaml`**：

```bash
export NVIDIA_API_KEY=nvapi-xxx
export CIVIL_QA_PROVIDER=openai
export CIVIL_QA_BASE_URL=https://integrate.api.nvidia.com/v1
export CIVIL_QA_MODEL=nvidia/nemotron-3-ultra-550b-a55b
# 输出预算与上下文窗口是两件事：max_tokens 只约束输出，与窗口无关。
export CIVIL_QA_CONTEXT_WINDOW=128000
export CIVIL_QA_MAX_TOKENS=4096
```

环境变量优先于 `.env`，两者都缺时进入离线演示模式（`--offline` 同理：关闭向量与精排，只走 BM25）。

临时代理、无额度时退回 BM25-only：

```bash
export CIVIL_QA_VECTOR=0 CIVIL_QA_RERANK=0
```

本地模型后端仍保留。把 `config.yaml` 的 `vector_backend / rerank_backend` 改成 `local`，此时需额外 `pip install sentence-transformers`，不产生 API 调用。

### 9.7 Render 镜像内的中文检索

`deploy/Dockerfile` 使用 `CIVIL_QA_RETRIEVAL_PROFILE=onnx`。构建时按固定版本下载 [BGE-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5) 的 [Xenova 量化版](https://huggingface.co/Xenova/bge-small-zh-v1.5) 和 [Kurolace Tiny 中文精排](https://huggingface.co/kurolace/kurolace-reranker-tiny-zh-v1)。模型卡分别标注 MIT 和 Apache-2.0。`scripts/build_retrieval.py` 校验权重和各自的分词器，并把公开法条的 512 维向量与校验清单写入 `/opt/qa-retrieval`。冷启动直接读镜像，当前实例的账号、会话和评测数据库仍使用临时存储。语料或模型版本更新时需要重建镜像。

在已有的 Render 服务中设置 `CIVIL_QA_VECTOR=1` 和 `CIVIL_QA_RERANK=1`，保留 `CIVIL_QA_OFFLINE` 关闭。检索不使用外部 API 额度，回答生成继续使用原有配置。两个开关可分别设为 `0` 停用，`CIVIL_QA_OFFLINE=1` 会关闭两路。未启用 ONNX 配置的本机继续使用 `config.yaml` 的原后端。

```bash
docker build -f deploy/Dockerfile -t civil-qa-local .
python tests/smoke_onnx_container.py civil-qa-local
```

检查 `/api/ready` 内的 `retrieval.vector_active`、`retrieval.rerank_active`、`retrieval.index_meta` 和 `retrieval_reasons`。在管理台检索诊断中，`vector_rank` 表示向量名次，`rerank_raw` 是原始分，`rerank` 是有效融合分。默认召回 50 条，对前 6 条做句对精排，其余候选保持原序。句对上限 128 个词元，每批 2 条，精排权重 0.15。低分差时保留融合前次序。任一层资源校验失败时仍能使用其他层。

---

## 十、监控管理平台

对齐 Langfuse / LangSmith 的核心抽象：**trace（一次请求）→ span（请求内的一步）→ event（离散事件）**。差别在于本项目把「外部接口调用的输入输出」当作一等公民 —— 每一次 `chat/completions`、`embeddings`、`reranking` 的请求体与响应体都落库，可在页面上逐字查看，而不只是记一条耗时。

### 10.1 功能模块

| 页面 | 路由 | 对应能力 | 内容 |
|---|---|---|---|
| 运行概况 | `/obs/overview` | Dashboard | 请求量 / 通过率 / P50·P95 延迟 / Token 用量 / 外部调用错误率、按小时趋势、状态分布、模型维度聚合、门控计数 |
| 作答明细 | `/obs/traces` | Traces 列表 | 按类型/状态/时间/关键词筛选，分页，行内耗时条形对比 |
| 作答详情 | `/obs/traces/:id` | Trace Detail | span 瀑布图、每个 span 的输入输出 JSON、编排事件时间轴、最终答案与引用清单 |
| 会话记录 | `/obs/sessions` | Sessions | 会话列表 + 完整问答正文（复用会话库），每条助手消息可跳到对应链路 |
| 模型调用 | `/obs/calls` | Generations | 出网调用：类型、模型、端点、状态码、耗时、token 入/出、请求与响应全文 |

### 10.2 数据记录范围

观测库 `data/observability.db`（三张表，独立于业务库）：

| 表 | 一行代表 | 关键字段 |
|---|---|---|
| `obs_traces` | 一次请求（一条问答、一次评测、一次独立外部调用） | `kind`(qa/chat/eval/external)、`status`、`session_id`、`question`、`answer`、`rounds`、`tokens_in/out`、`latency_ms`、`external_calls`、`errors`、`gate`、`checks` |
| `obs_spans` | 请求内的一步 | `type`(generation/embedding/rerank/retrieval/span)、`parent_id`、`depth`、`provider`、`model`、`endpoint`、`status_code`、`request`/`response`、`request_chars`、`truncated`、`input_tokens/output_tokens` |
| `obs_events` | 编排层事件 | `event`(start/intent/decision/search/evidence_delta/verify/gate_triggered/blocked/final/nudge)、`seq`、`ts`、`payload` |

三类存储的分工：

| 存储 | 用途 | 是否可重建 |
|---|---|---|
| `logs/traces.jsonl` | 原始事实源，一行一事件，可复算 | 否（运行产物） |
| `data/observability.db` | 供查询与聚合 | 否，但可 `--prune` 清理 |
| `data/sessions.db` | 会话正文（用户问了什么、答了什么） | 否 |

**记录边界（三点都写进论文的取舍）**：

1. **脱敏**：请求体里 `api_key / authorization / token / secret` 等**整键名**被替换为 `***`。按整键匹配而非子串匹配 —— 否则 `max_tokens` 会被误伤。
2. **截断**：单条请求/响应默认上限 `observability.max_body_chars=20000`，超出即截断并置 `truncated=1`，页面上有标记。
3. **向量摘要**：embedding 响应是 2048 维浮点，单次调用上 MB 且无排障价值，故只存「条数 / 维度 / 前 5 维 / usage」；其余类型存全文。

### 10.3 与问答的集成方式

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
3. **上下文用 `contextvars` 传播**，不给 Driver / 客户端加 `trace_id` 参数 —— 观测需求不该焊进业务签名。线程边界（如 embedding 分批并发）拿不到上下文时，外部调用自建 `external` 独立 trace，保证「所有外部调用都有记录」在进程级成立。
4. **观测是旁路**：任何写入异常都被吞掉并退化为 no-op；`CIVIL_QA_OBS=0` 或 `observability.enabled=false` 可整体关闭，问答行为不变。

### 10.4 脚本

| 脚本 | 用途 | 何时用 |
|---|---|---|
| `scripts/init_obs_db.py` | 建表（幂等）+ 结构校验 + 过期清理 | 首次部署、改表结构后、定期清理 |
| `scripts/start_platform.py` | 一键拉起问答 + 监控 | 日常启动、答辩演示 |

```bash
python scripts/init_obs_db.py --check                  # 幂等校验
python scripts/init_obs_db.py --prune 30 --vacuum      # 清理 30 天前观测数据并压缩
python scripts/init_obs_db.py --reset --yes            # 重建观测库（清空链路，不动会话库）
```

启动脚本之所以不只 `uvicorn.run`：前端产物缺失、索引缺失、端口占用这三件事，在答辩现场表现为「页面白屏 / 检索为空 / 启动报错」，提前一步检查比事后排查便宜得多。

---

## 十一、目录结构

```
app/
├── corpus/          # 语料层
│   ├── cn_number.py     # 中文数字 ↔ 阿拉伯数字（锚定的地基）
│   ├── parser.py        # 编/分编/章/节/条 结构化 + STATUTE_SOURCES 登记表
│   ├── db.py            # SQLite 元数据与 FTS5
│   └── chunk.py         # 款级子块
├── retrieval/       # 检索层
│   ├── understanding.py # 查询理解：编章先验 / 显式条号
│   ├── bm25.py          # 词法检索 + 同义扩展 + 条号加成
│   ├── vector.py        # 向量检索
│   ├── rerank.py        # cross-encoder 精排
│   ├── expand.py        # 关联扩展（二跳，默认关）
│   └── hybrid.py        # RRF 融合 + 元数据治理 + 诊断
├── loop/            # 编排层（控制权所在）
│   ├── gates.py         # 六道资源门控
│   ├── protocol.py      # 工具白名单 + 提示词 + 决策解析
│   ├── driver.py        # OpenAI 兼容 / 脚本化假模型
│   ├── fc.py            # Function Calling 通道（默认关）
│   ├── evidence.py      # 跨轮累计的证据池
│   ├── engine.py        # 主循环
│   ├── pipeline.py      # 固定流水线（双模式对照的基线）
│   └── trace.py         # 一行一事件轨迹
├── verify/          # 验收层
│   ├── anchor.py        # L2 条文号锚定 + L1 数值锚定
│   ├── repeal.py        # 时效守卫（废止法映射）
│   └── verdict.py       # 五步判定树
├── chat/            # 会话层（SQLite，含 owner_id 归属）
├── auth/            # 身份层（用户 / 令牌 / 审计 / RBAC）
├── security/        # PII 脱敏
├── safety/          # 输入输出护栏
├── guard/           # 限流配额与熔断
├── observe/         # 观测层（旁路，写失败自动降级）
└── api/             # 服务层（runtime 单例 + 路由挂载 + SPA 托管）

web/src/             # Vue 3 前端（Vite）
├── views/           # 用户问答 / 控制台 7 页 / 监控 4 页 / 身份 3 页
└── styles/          # tokens / layout / comps / viz

assets/              # README 配图（架构图 + 界面截图）
scripts/             # 构建、部署、评测、诊断脚本
data/                # 语料、索引（可重建）、会话库、观测库
```

---

## 十二、关键设计决策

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

**5. 观测数据独立于业务库。**
观测库可整体清理而不影响会话；会话正文可迁移而不丢链路。

**6. 用 opaque token + 数据库会话而非 JWT。**
本系统只有一个后端消费令牌，且需要「登出即失效、禁用账号立即生效」；JWT 的无状态优势用不上，撤销还得再引入黑名单。SSE 鉴权走 Cookie，因为 `EventSource` 无法附加请求头。

---

## 十三、与开题方案的差异

| 项 | 开题报告 | 本实现 | 原因 |
|---|---|---|---|
| 驱动协议 | Function Calling 主、JSON 降级 | 双通道：默认 JSON，`CIVIL_QA_FC=1` 走 FC 主、失败自动降级回 JSON | 两条通道共用同一工具白名单（`protocol.TOOLS` 同源生成 schema）。实测 FC 代码路径可通，但 v5/v6 提示词 + `tool_choice=auto` 下 38/38 次决策无 `tool_calls`；`required` 能归零非法率却使 13/13 题 `give_up`，故默认 `auto` |
| 计划内检索 | 并行代执行 | 顺序执行 | 并行引入结果顺序不确定性，影响可复现性 |
| 语料范围 | 民法典 + 酌情纳入单行法 | 民法典 1260 + 10 部单行法 1428 + 13 部司法解释 466 = **3154 条 / 24 部** | 题集答案直接依赖司法解释的条文（违约金 30% 口径、彩礼返还、担保推定等），不收录会答错 |
| 门控触发后 | 输出引导话术 | 降级 + 附「已检索条文」清单 | 把失败也变成可核对的信息 |
| 元数据过滤 | 未展开 | 硬过滤 / 软先验两级 | 编章硬过滤会破坏跨编召回 |

---

## 十四、身份与安全

系统从「单机演示」升级为有主体边界的服务，算法层零改动。

| 能力 | 实现 |
|---|---|
| 匿名身份 | `HttpOnly` Cookie `civilqa_owner`，会话按浏览器隔离；换浏览器看不到别人的会话 |
| 登录 | `/admin/login`，opaque token（库里只存 `sha256`），`scrypt` 密码哈希，默认 8 小时有效 |
| 端点分级 | 公开：`/api/health`、`/api/article`；用户：`/api/chat/*`；管理：其余全部 + `/api/monitor/*` |
| 归属校验 | 跨主体带他人 `session_id` 一律 404（不泄露存在性）；列表接口只返回自己的会话 |
| 审计 | 登录成功/失败、登出、配置变更、索引重载、越权拒绝；同 IP 同路径 60 秒去重 |
| PII | 手机号/身份证/银行卡/邮箱在入模前与落库前脱敏，会话标题同样脱敏；身份证过 mod 11-2 校验位，避免把 18 位卡号误判 |

**初始管理员凭证**

- 优先读 `CIVIL_QA_ADMIN_PASSWORD`；
- 未设置时首次启动随机生成，写入 `data/bootstrap_admin.txt`（权限 600，已 gitignore），密码**不打印到 stdout**（容器日志可能被第三方日志服务读到）；
- 线上部署请始终用 `CIVIL_QA_ADMIN_PASSWORD` 注入固定密码。

**开关**

```bash
export CIVIL_QA_AUTH=0        # 关闭鉴权，仅用于单机离线演示
export CIVIL_QA_MASK_PII=0    # 关闭 PII 脱敏（调试用，不建议）
```

> PII 只做确定性格式：姓名需要 NER，正则会把「本人」「相对人」误判，破坏法律语义，因此姓名的处理放在提示词层（要求不复述当事人身份）。

---

## 十五、已知限制

这一节和「当前状态」同等重要 —— 负结论不隐藏。

1. **完成率与 gold 覆盖率存在落差。** 端到端实测中系统能稳定走完流程并给出「看起来合格」的答案，但引用条文与 gold 最小集的完全重合率偏低。多引不扣分，但这确实掩盖了部分真实质量问题。
2. **多轮第 2 轮易降级。** 逐轮诊断实测 5/5 题第 1 轮 pass、第 2 轮全 degraded（同一 column 连续 3 次），已有 `raw_head` 可精确定位字符，修复是下一步第 2 项。
3. **非法 JSON 仍存在**。取证显示非法输出多为模型在正确闭合后又多写 `]` 或 `}`,现有补救只覆盖「JSON 后跟自然语言」，抓不到「JSON 内部多闭合」。
4. **款级子块、引用补引、FC 主通道三项已判定为负结论**，代码保留但默认关；论文按「已实现、收益为负/为零」写，不改写成正面结论。
5. **上游模型随时可能下线**。半年内已发生两次（一家 100 s+ 无响应、一家转 DEGRADED），系统靠熔断降级而非硬崩，但可用性依赖上游。
6. **语料是公开法条与司法解释文本**，不含判例；案例库 `data/cases/` 为独立种子，未接入主检索链路。

---

## 十六、下一步（按收益排序）

1. **补一条「JSON 内多余闭合符号」的补救**：13 题子集上非法率 31.58%/35.00%，是当前最小改动、可直接降低非法率的一步。
2. **multi 第 2 轮的上下文注入**：逐轮诊断已定位到具体字符位置。
3. **关联扩展（二跳）在多法语料下的分类型收益复核**：整体三项上升但 multi 类下降，需要判定是「类别特性」还是「实现缺陷」。
4. **去掉 JSON-only 约束的 FC 提示词版本**：实验已证 53 字符最小提示词 + `auto` 能稳定拿到 `tool_calls`，需独立预注册与对照。
5. **双模式对照跑批**：`scripts/compare_modes.py` 已就绪，跑批仍 hold。

已闭合（不再列为下一步）：款级子块索引（已消融，负结论）、检索层消融正式跑批（R1–R5 100 题主表 + 同健康态关组件对照）、质量基线（`data/eval/baseline.quality.json`）、引用自动补引（两次独立测量判负）。

---

## 十七、免责声明

本系统仅依据公开法条文本做检索与说明，输出不构成法律意见。涉及具体权益的重大事项，请咨询执业律师。

本项目为本科毕业设计，未附开源许可证；如需引用或复用其中的思路与代码，请先联系作者。
