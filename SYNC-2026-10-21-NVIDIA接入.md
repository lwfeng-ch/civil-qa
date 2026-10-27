# 同步：模型全面切换至 NVIDIA NIM（2026-10-21 晚）

> 面向同工作空间并行会话。本次改动集中在**模型接入层与配置层**，不含提示词内容变更（提示词改动见 `SYNC-2026-10-21-提示词优化与法律验证.md`）。
> 复核：`git diff app/nvidia.py app/retrieval/vector.py app/retrieval/rerank.py app/loop/driver.py app/config.py config.yaml`

---

## 0. 一句话结论

embed / rerank / chat 三个能力已全部切到 NVIDIA NIM，向量索引已重建（1260 条 × 4096 维），端到端问答通过验收；**接口行为与官方示例有 4 处实质差异**，照抄示例会直接失败，见第 2 节。

---

## 1. 三类模型与端点

| 能力 | 模型 | 端点 | 鉴权 |
|---|---|---|---|
| Embedding | `nvidia/nemotron-3.5-embed-8b` | `https://integrate.api.nvidia.com/v1/embeddings` | `Authorization: Bearer $NVIDIA_API_KEY` |
| Reranking | `nvidia/nemotron-3.5-rerank-8b` | `https://ai.api.nvidia.com/v1/retrieval/nvidia/nemotron-3.5-rerank-8b/reranking` | 同上 |
| Chat | `deepseek-ai/deepseek-v4.1-flash` | `https://integrate.api.nvidia.com/v1/chat/completions` | 同上 |

注意 rerank 在 `ai.api.nvidia.com`，与另两个不同域，因此配置里 `embed_base_url` 与 `rerank_url` 分开。

---

## 2. 实测差异（照抄示例一定失败的四点）

| # | 示例写法 | 实际行为 | 本项目的处理 |
|---|---|---|---|
| 1 | `extra_body={"modality":…,"input_type":…,"truncate":…}` | `extra_body` 是 OpenAI SDK 的语法糖，SDK 会展开到顶层；**裸 HTTP 发送会 400** `unknown field 'extra_body'` | 三个字段直接放请求顶层（`app/nvidia.py:_embed_batch`） |
| 2 | `modality=["text_image"]`（示例同时带图） | **纯文本输入配 `text_image` 会 422**；文本必须 `["text"]` | 默认为 `text`，仅当真的传入 `images` 时自动切 `text_image` |
| 3 | rerank 示例只 `print(response.json())` | 返回结构是 `{"rankings":[{"index","logit"}]}`，不是 OpenAI 的 `data[]`；**`logit` 可负**，不是 0–1 概率 | 单独解析，降序返回 `(index, logit)` |
| 4 | rerank 常带 `top_n` | **该端点不接受 `top_n`**，返回 400 `extra_forbidden` | 不发送该字段，裁剪在客户端做；`top_n` 参数保留仅为调用语义清晰 |

另两条工程事实：

- embedding **4096 维**（`embed_dimensions=0` 用模型默认）；
- 单批 32 条约 **29 秒**，1260 条串行要 20 分钟 → 已改成**按批并发**（`embed_concurrency: 4`），实测约 5 分钟建完。

---

## 3. 100 万上下文如何落地

上下文长度不是"把某个数字改大"，它同时影响五处：

| 参数 | 值 | 位置 | 说明 |
|---|---|---|---|
| `llm.context_window` | 1 000 000 | config.yaml | 声明窗口；接口 `/models` 未返回 `context_length`，实际上限以服务端为准 |
| `loop.token_budget` | 700 000 | config.yaml | 取窗口 70% 作闸门，留余量 |
| `llm.max_tokens` | 16 384 | config.yaml | **输出上限，不是窗口**；示例的 262144 对 JSON 协议问答没有意义，只会更贵更慢 |
| `llm.max_tokens_cap` | 65 536 | config.yaml | 输出被思维链吃光时自动扩容的上限 |
| `loop.observation_max_chars` | 8000 | config.yaml | 单条证据回填上限，原 1200 在百万窗口下过于保守 |
| `loop.history_pairs / history_max_chars` | 12 / 8000 | config.yaml | 多轮回填规模（原 10 条 / 800 字） |

`Engine` 启动时算 `context_limit = min(token_budget, window×0.8)`，`_trim()` 在超限时从最早的历史对开始丢。**注意**：分块层面本项目没有固定长度切分——检索单元是"条"，最长条文 398 字，远小于窗口，所以这里没有"分块参数"可调；实际可调的截断只有证据回填、历史投影与 embed 的 `truncate=END`。

---

## 4. 改动文件

| 文件 | 内容 |
|---|---|
| `app/nvidia.py` | **新增**。统一客户端：Bearer 鉴权、429/5xx 重试（尊重 `Retry-After`）、embed 分批+并发+归一化、rerank 解析 |
| `app/config.py` | 新增 `NvidiaConfig`；`LLMConfig` 增加 `top_p/context_window/max_tokens/max_tokens_cap`；`LoopConfig` 放大预算与截断；新增环境变量读取与 `CIVIL_QA_OFFLINE` 开关 |
| `app/retrieval/vector.py` | 双后端（`nvidia` / `local`），passage/query 分开编码，索引元数据校验（换模型/换后端要求重建） |
| `app/retrieval/rerank.py` | 新增 `NvidiaReranker` + `build_reranker()` 工厂；保留本地 CrossEncoder |
| `app/retrieval/hybrid.py` | 按需创建客户端；向量初始化失败自动降级为 BM25-only；NVIDIA 后端不在请求路径现场建索引 |
| `app/loop/driver.py` | `top_p`/`max_tokens` 可配；`reasoning` 仅在 OpenRouter 端点发送 |
| `app/loop/engine.py` | 上下文预算与历史投影参数化（`history_pairs` / `_trim(token_limit)`） |
| `app/cli.py` | `ingest` 增加第 4 步构建向量索引（失败不阻断入库）；`demo` 强制离线 |
| `app/api/admin.py` | 持久化配置时剔除 `nvidia.api_key`（原先会把环境变量里的密钥写进 config.yaml） |
| `scripts/build_web.py` | 修复复用不完整 `node_modules` 导致构建失败 |
| `tests/test_nvidia.py` | **新增 11 个离线契约测试**：禁止 `extra_body`、modality 切换、分批归一化、rerank 解析、索引后端校验、环境变量优先级 |
| `config.yaml` / `.env.example` / `.env` | 配置切换，密钥只留在 `.env` 与系统环境 |
| `web/src/views/Settings.vue` | 管理台提示文案改为 NVIDIA 口径 |
| `README.md` | 技术选型、真实模型接入、向量/精排启用方式 |

---

## 5. 验证结果

**检索消融**（8 道验证题，命中 gold 的题数）：

| 配置 | top-1 | top-3 | top-5 |
|---|---|---|---|
| BM25 + 编章先验 | 5/8 | 6/8 | 6/8 |
| + NVIDIA 向量 | 6/8 | **8/8** | 8/8 |
| + 向量 + NVIDIA 精排 | **8/8** | 8/8 | 8/8 |

典型案例：「房东不退押金」在纯 BM25 下 top-3 全是融资租赁（760/758/716），gold 733 根本不在列；加向量后 733 进 top-3；加精排后 733 排第 1。

**端到端**：2 轮通过验收，引用 `733/714/711/710/734`，无融资租赁噪声；耗时 78s（两轮 LLM + 两次向量检索 + 两次精排），token 估算 6026。

**回归**：`pytest -q` → **1355 passed**（1344 + 新增 11）。

---

## 6. 兼容性问题清单

1. **环境变量优先于 `.env`**。当前机器已存在 `NVIDIA_API_KEY=nvapi-6Fea…`，`.env` 里写的是另一个 key（`nvapi-TKaO…`），实际生效的是**环境变量那个**。要强制使用 `.env` 的值，需先 `unset NVIDIA_API_KEY` 或改系统环境。
2. **`reasoning` 参数是 OpenRouter 私有字段**，NVIDIA 端点不认，现已按 base_url 判断后再发。若你切回 OpenRouter，`CIVIL_QA_REASONING` 仍有效。
3. **rerank 用 logit 覆盖 `hit.score`**，所以轨迹里会出现负分（-2.7 量级）；原始融合分保存在 `features.pre_rerank_score`。别拿 `score` 当 0–1 相关性看。
4. **模型返回 `reasoning_content`**（不是 OpenRouter 的 `reasoning_details`），且计入 `completion_tokens`。JSON 协议下正文仍正常；若遇到"正文为空、finish_reason=length"，说明输出预算被思维链吃光，driver 会自动扩容重试一次。
5. **延迟明显上升**：单题约 78s（原 OpenRouter 免费模型约 40–130s 波动）。前端 SSE 会持续推送过程事件，但答辩演示要预留时间。
6. **embedding 建库有一次性成本**：约 5 分钟、40 次请求。索引已提交前的 `data/index/vectors.npz`（20.6 MB）；若语料或 embed 模型变化，必须重新 `ingest`，否则 `VectorIndex.load` 会直接报错要求重建（不静默算错）。
7. **无 key / 无网络时**：向量层跳过、精排跳过，检索退化为 BM25-only，主链路不中断；`CIVIL_QA_VECTOR=0 CIVIL_QA_RERANK=0` 可显式关闭。
8. **测试必须离线**：`tests/conftest.py` 注入了 `CIVIL_QA_OFFLINE=1`。如果你新增的测试需要真实网络，请显式 monkeypatch，不要依赖默认配置。
9. **`data/sessions.db` 会随演示变化**（本次跑了几次 ask），属运行产物。

---

## 7. 回滚

```bash
# 只回退到本地向量/精排（保留 NVIDIA 对话模型）
# config.yaml: vector_backend: local / rerank_backend: local
pip install sentence-transformers

# 完全回退到 OpenRouter
# .env 里注释 NVIDIA 段，取消 OpenRouter 注释；config.yaml 的 llm.base_url/model 同步改回
```

向量索引与后端绑定，切换后端后必须重新 `python -m app.cli ingest`。
