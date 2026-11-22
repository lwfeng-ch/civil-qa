# 民事法律智能问答系统 · Agent Loop + RAG 优化实施报告

> 生成时间：2026-11-15（Asia/Shanghai）
> 执行方式：DSH Agent Teams（Lead + `eval-audit` + `applicability` + `gen-discipline` 四线并行）
> 输入任务书：外部提供的《民事法律 Agent Loop + RAG 系统优化执行提示词》（位于桌面，**不是本仓库文件**）
> 任务范围：以**本仓库实际代码与交接文档为准**执行任务书的 P0/P1 目标；与任务书不一致处见 §0.3

---

## 0. 阅读须知

### 0.1 五类陈述的标识约定（**不得跨级引用**）

| 标识 | 含义 | 论文可引用性 |
|---|---|---|
| 【已验证事实】 | 有代码行、原始 json 或可重跑命令支撑，本报告给出复核方式 | 可，须连同限定语一并引用 |
| 【实现情况】 | 代码已写入仓库并过门禁，但**未在真实数据上验证收益** | 只能写「已实现」，不能写「已改善」 |
| 【实验结果】 | 真实跑批产出的数据 | 可，须注明跑次、n、分母 |
| 【待验证假设】 | 尚未经测试的判断 | 不可 |
| 【人工审核事项】 | 需法律专业人员核对 | 不可，只能列为待办 |

### 0.2 本轮最重要的一句话

**本轮已跑真实模型，但结论比「跑过」更保守：没有观察到超过基线的收益。**

2026-11-15 22:00–23:40，Lead 用同一份代码、同一 12 题（`T02,T04,T05,T06,T08,T09,T16,T46,T49,T56,T57,T64`，seed=42 分层抽样 ∪ 五个强制纳入的回归题）、同一语料/模型/检索参数，**串行**跑了 9 个臂（A0 基线 28 题 + A0b 基线重复 12 题 + A1–A7 消融），全部为真实模型调用，`reports/eval-opt-A*.json` 已落盘。

三条实测结论（完整表格见 §8.1b）：

1. **三处实现缺陷是真实的，且修复有效**——有代码行与轨迹证据，不受噪声影响：`v10` 纪律条款与 `CIVIL_QA_GEN_DISCIPLINE` 耦合、`missing_question_points` 近乎恒真、`refs:N` 被误读为门控量。
2. **「四开关 + v10」这组叠加在当前生成模型上没有超过基线**：全部缺陷修完后的 A7 为 7/12，低于 A0 的 11/12 与 A0b 的 10/12。
3. **基线自身就有噪声**：A0 与 A0b 什么都没改，`passed` 差 1 题、`gold_cover_rate` 从 0.1667 跳到 0.3333。故本报告设一条硬门槛：**±1 题以内的臂间差异一律「不可判」**，所有解读都按此执行，越界即撤回。

凡是超出这套 12 题单跑样本精度的说法，本报告一律不写。

### 0.3 与外部任务书的差异与裁剪（重要）

任务书的问题清单有几处与本仓库实况不符，按「以实际代码为准」处理：

| 任务书要求 | 本仓库实况 | 处理 |
|---|---|---|
| P0-2「优先使用语料已有结构化元数据」 | `data/index/articles.jsonl` 字段仅 `law/law_no/article_no/part/chapter/section/statute/effective_date/status/source_file/id`，**无适用主体/构成要件/适用场景/例外** | 改为「字面命中抽条件 + 113 条待人工核验清单」，**未生成任何法律结论性元数据** |
| P0-4「优化提示词」 | 硬约束：`PROMPT_VERSION` 默认必须仍 `v4`，`v1`–`v9` 是不可改的历史快照 | 新增 `PROMPT_V10`（仅显式 `CIVIL_QA_PROMPT=v10` 生效），**v1–v9 一字未改** |
| 6.4 消融 V0–V6 七版本全量 | 100 题一次约 35–60 分钟、约 100 万 token | 用户已放开「避免 100 题」的旧约束后，改为**同 12 题、单变量、串行 9 臂**（A0/A0b/A1–A7，见 §8.1b，全部真实模型）；**未跑 V0–V6 七版本全量**，如实记录为未做 |
| 2.2「需回原始 JSON 核实 77/100、74/93」 | 原始 json 齐备 | 已独立复算，结论见 §7 |

---

## 1. 项目与执行环境概况

【已验证事实】

| 项 | 值 |
|---|---|
| 工作目录 / 分支 | `D:\work\毕设` / `main` |
| 起始 HEAD | `b92c6cf`，本地 commit **58** 个 |
| 远端 | `git remote -v` **为空**（无 remote，故不能断言「未 push」，只能说 58 个 commit 在 `refs/heads/main`） |
| Python | `D:/ProgramData/anaconda3/envs/civil-qa/python.exe`（裸 `python` 缺依赖） |
| 必需环境变量 | `PYTHONIOENCODING=utf-8 PYTHONUTF8=1` |
| pytest 参数 | **必须** `-o addopts=""`（`pyproject.toml` 已有 `addopts="-q"`，叠加成 `-qq` 会吞掉汇总行） |
| ruff | 裸 `ruff` 不存在，必须 `python -m ruff check` |
| 中文路径 | 必须用 `win_bash`（`bash` 在中文路径下 exit 1） |
| 语料索引 | `data/index/`：**2688 条条文 / 11 部法律**，vectors 2688×2048，chunks 2859 块 |
| 代码规模 | `app/` 66 个 `.py`；`tests/` 测试文件数在上一轮基础上**本轮再增 3 个**（`test_judge_semantics.py` / `test_prompt_v10_coupling.py` / `test_refs_semantics.py`） |
| 测试基线 | 本轮开始时 **2122 passed**；收尾 **2191 passed / 0 failed**（+69 全为新增守卫，无改动既有断言） |
| 报告存量 | `reports/` 94 个产物；本轮再增 9 个 eval json（A0/A0b/A1–A7）+ 3 份分析文档 + 3 份 `_tmp` 只读脚本 |

**11 部法律的条文分布**【已验证事实】：民法典 1260、民事诉讼相关 306、公司法 266、保险法 185、企业破产法 136、道路交通安全法 124、合伙企业法 109、劳动合同法 98、个人信息保护法 74、著作权法 67、消费者权益保护法 63。

---

## 2. 原始架构与关键文件

【已验证事实】

```
app/
├── loop/            Agent Loop：engine(主循环) protocol(提示词/协议) driver(模型调用)
│                    gates(六道资源门控) citation(补引) evidence(证据池) fc(原生工具调用)
├── retrieval/       hybrid(融合检索) bm25 vector rerank expand understanding
├── verify/          verdict(验收闸门) anchor(条号锚定) repeal(废止法)
├── judge.py         评测判定（status / ok / 各指标）
├── eval.py          评测执行器
├── applicability/   ★本轮新增：条文适用性
└── api/ auth/ web/  FastAPI + Vue3（44 条路由，含 /admin/models）
```

**本轮改造涉及的关键位置（Lead 独立读码确认）**

| 职责 | 位置 | 说明 |
|---|---|---|
> **行号声明**：下表行号均为 **2026-11-15 收尾时 `grep -n` 实测值**。本轮 `app/judge.py` +341 行、`app/verify/verdict.py` +6 行后，旧文档里的 456/459/472/416/392/208/172/879/914 等数字**全部失效**，勿再引用。

| 职责 | 位置（实测） | 说明 |
|---|---|---|
| `status` 置位 | `app/loop/engine.py:987`（`_finish`）/ `:1012`（`_degrade`） | `verdict.status=="pass"` → `passed`，**其余一律 `give_up`/`degraded`** |
| `ok` 三态 | `app/judge.py:660-662` | 拒答题取 `refusal_ok`（`:660`）；其余 = `passed and not must_not_hit and not meta_speech`（`:662`） |
| `completion_rate` | `app/judge.py:737` | `count(status=="passed") / n` |
| `overall_ok_rate` | `app/judge.py:740` | 分母**剔除 `ok is None`**，并单列 `n_ok_needs_review` |
| `refusal_ok=None` 唯一来源 | `app/judge.py:640` | 「应拒答却作了实质回答」→ 待人工核，不判正误 |
| `refusal_accuracy` 分母 | `app/judge.py:755` | **refusable ∩ refusal_ok 非 None**，毗邻 `n_refusal_needs_review` |
| `max_refs` 唯一硬执行点 | `app/verify/verdict.py:222-231` | `len(report.ok) > max_refs` 即打回，写 `too_many_refs:N`（`:226`） |
| `max_refs` 定义 | `app/config.py:181` | `max_refs: int = 6` |
| P0-1 派生字段派生点 | `app/judge.py:419`（`_derive_semantics`）、`:369`（`failure_kind`） | 逐题 12 字段 + 失败分档 |
| 提示词版本 | `app/loop/protocol.py:250` | `PROMPT_VERSION = os.getenv("CIVIL_QA_PROMPT", "v4")`（本轮未漂移） |
| 提示词渲染 | `app/loop/protocol.py:681`（`build_system_prompt`）/ `:692`（`{{TOOLS}}` 替换）/ `:656`（`tools_block`） | v10 纪律关时经 `resolve_render_version` 退回 v4，正文与工具块一起退 |

---

## 3. 优化前问题及代码证据

### 3.1 评测口径混用（P0-1）

【已验证事实】原始 json 独立复算：

| 跑次 | `status` 分布 | `ok` 分布 | `completion_rate` | `overall_ok_rate` |
|---|---|---|---|---|
| `eval-2688-full` | passed 75 / degraded 16 / give_up 8 / blocked 1 | True 67 / False 23 / None 10 | 0.75 | 0.7444（67/90） |
| `eval-2688-jsonmode` | passed 77 / give_up 11 / degraded 11 / blocked 1 | True 74 / False 19 / None 7 | 0.77 | 0.7957（74/93） |
| `eval-2688-transport` | passed 86 / give_up 11 / degraded 2 / blocked 1 | True 78 / False 12 / None 10 | 0.86 | 0.8667（78/90） |

**问题**：`status` 与 `ok` 是两套判据，混用会得出相反结论。交叉表（jsonmode）：`passed×ok=None 7`、`give_up×ok=True 1`（T77）、`degraded×ok=True 3`（T80/T85/T88）、`blocked×ok=True 1`（T78）——即**4 道「非 passed」的题是正确的范围守卫拒答**。

### 3.2 引用「真实存在但不适用」（P0-2/P0-3）

【已验证事实】从 json 逐题取字段（不采信人工印象）：

| 题 | status | ok | gold | 实际引用 | 交集 |
|---|---|---|---|---|---|
| T46 | passed | True | 第1199、1200条 | 第1198、1188、**1201**、1173条 | **0 / 2** |
| T09 | passed | True | 第496、497、577条 | 个信法14、消保法9、第543条 | **0 / 3** |
| T05 | passed | True | 第311、1062条 | 第1062、301、214、1060条 | 1 / 2（`key_point_rate=0.0`） |
| T04 | passed | **False** | 第271、282、283条 | 第282、278、942、287条 | 1 / 3（触 `must_not`「答归物业所有」） |
| T78 | blocked | True | — | — | 0 / 0（**正确拒答**） |

T46 的形态是第1199条（**无**民事行为能力人在教育机构受害 → 过错推定）与第1201条（**限制**民事行为能力人 → 补充责任）**语义高度相邻、适用主体不同**，纯语义检索必然混淆。现有 `gold_hit_rate` 只算「引到几条」、不算「引的是不是应当适用的那条」，属**度量盲区**。

### 3.3 无「部分回答」出口（P0-5）

【已验证事实】`app/loop/engine.py:987` 与 `:1012` 只有两个出口（行号为 2026-11-15 实测值）：`passed` / `give_up` / `degraded`。`partially_answerable`、`insufficient_evidence`、`max_iterations_reached` 等语义**全部塌缩成 `give_up`**，`_degrade` 文案固定为「暂不作答」。这是「19 道不合格里 18 道是没给答案」的结构性原因，不是模型偷懒。

### 3.4 引用数量门控（P1-1）

【口径更正 · 已验证事实】本节旧版把 `refs:N` 当成「超限打回分布」，**这是错的**。2026-11-15 逐处复核后的结论：

**`refs:N` 是信息项，不是门控量。** `app/verify/verdict.py:176` 的 `res.checks.append(f"refs:{len(report.checks)}")` 位于 `if report.blocking` **之前，无条件执行**；`report.checks` 由 `app/verify/anchor.py` 对 `extract_refs(answer)` 抽到的**每一条**引用写法逐条 append（含悬空、含编造、含重复写法）。因此 N = 末轮正文里被正则识别出的引用写法条数，与 `max_refs` 无关，也不表示「过多」或「过少」。

**真正的打回 check 是 `too_many_refs:{n}`**：`app/verify/verdict.py:222` 的 `if self.cfg.max_refs and len(report.ok) > self.cfg.max_refs`，`:226` 写 `too_many_refs:{len(over)}`。二者不可混用。

**全库实测：`too_many_refs` 触发 0 次。** 复核 `reports/eval-*.json` 全部 **19 个文件**（含 100 题整跑 `eval-2688-transport`），`too_many_refs` 计数 **0**；`refs:` 分布为 `{refs:4 → 143, refs:5 → 113, refs:3 → 109, refs:6 → 79, refs:2 → 38, refs:1 → 1, refs:7 → 1}`，唯一那个 `refs:7` 是 T85（`dangling_stripped:1`、citations=4、**pass**）。本轮 A0–A7 八臂同样 **0 次**触发，参考实际引用条数全部 ≤ 6。

> **⚠ 2026-11-16 追加更正（本节结论的适用范围被收窄）**：上述「0 次触发」只适用于 `CIVIL_QA_REF_BUDGET` 关、且未开 `v10` 的那批数据。T46 三次串行单题探针（`v10` + 四开关 + `JSON_MODE`，`prompt_fingerprint=8eae43e2` / 4179 字符）实测 **`too_many_refs` 会真的触发**：rerun 2 的 verify 序列为 `attempt1 ['refs:7','too_many_refs:7']` → `attempt3 ['refs:7','too_many_refs:7']`。因此「该门控从未触发」这一表述**不成立**，正确表述是「在不开作答层开关的基线上从未触发，在 `v10 + 四开关` 臂上会触发」。
>
> 顺带暴露一个更严重的 loop 级缺陷（run 2 轨迹为铁证）：`too_many_refs`（上限 6，要求删）与 chain 的「核心结论无支撑」（要求补）**互相踢球** —— 删→chain 打回→补→超限→再删，四次重试原地打转，21,732 token 换一句 84 字符模板。两个约束各自合理、合起来无解，而系统里没有任何一层负责裁决该冲突。此条已列为待修项，不是「优化成果」。

**因此旧结论「模型稳定收敛在 7 条而阈值是 6、打回 32 次」没有原始数据支撑**，它只存在于文档之间的互相引用里。本报告按**口径更正**记录，不作为优化成果。

**`max_refs` 的真实执行点（本轮实测行号；旧文档的 172/208-223/246/814 均已失效）**

| # | 位置 | 作用 |
|---|---|---|
| 1 | `app/config.py:181` / `config.yaml:83` | 定义处，均为 6 |
| 2 | `app/verify/verdict.py:222` | **唯一硬执行点**：`len(report.ok) > max_refs` → 打回 `too_many_refs:N`（`:226`），反馈给出「必须删掉 N 条」 |
| 3 | `app/verify/verdict.py:176` | 信息项 `refs:N`，**不是门控** |
| 4 | `app/verify/verdict.py:260` | `max_citations=8` 截断最终 citations（另一条上限） |
| 5 | `app/loop/citation.py:329 / :354` | 默认 `DEFAULT_MAX_REFS=6`；补引余量 `room = max_refs - 已引` |
| 6 | `app/loop/pipeline.py:276` | 降级出口把引用上限当**展示条数**复用 |
| 7 | `app/loop/protocol.py:207 / :284 / :334` | 提示词里 **3 处**硬编码「最多引 6 条」（与配置不同源；旧文档只记了 1 处） |
| 8 | `app/loop/engine.py:970-985` | 维度补引前先按 `max_refs` 判 `room` → 这才是「补引前置判」（旧文档写的 855-864 实际是 `_force_answer` 的 verify 段） |
| 9 | `app/loop/engine.py:222 + 607-612` | 引用预算读取；verify **之前**的确定性裁剪 |
| 10 | `scripts/run_eval.py:547 / :579` | 评测侧 `over_cite_rate_last_turn` 复用 `refs:`，阈值**硬编码 3**（与 `max_refs` 不同源，本轮只记录未改，见 §10 R-13） |

新增守卫 `tests/test_refs_semantics.py`（10 例）把上述语义钉死，其中「6 条 ok + 1 条悬空 → `refs:7` 且 pass、citations=6」精确复刻了历史 T85 的形态。

### 3.5 无差别重试（P1-2）

【已验证事实】原 `engine.py` 的打回路径对任何 `verdict.status != pass/give_up` 一律回注 `verdict.feedback` 后重来，**不区分缺陷类型**，也不区分「是否需要新证据」。

---

## 4. 实际实施的优化方案

### 4.1 P0-1 评测口径（上一轮只落文档，**本轮已落到代码**）

【实现情况·本轮】上一轮这条线的交付是「只读审计 + 文档」，`grep 'execution_status|answer_status|refusal_correctness|applicability_correctness' app/` 当时**零命中**——口径写进了报告，代码里没有。本轮把它落到 `app/judge.py`（**483 → 822 行，+341/−3**）：新增 `DERIVED_FIELDS` 单一来源与 `_derive_semantics()`，逐题输出 12 个派生字段；汇总层每个比率都带分母（`correctness_rate` + `n_correctness_denominator` + `n_correctness_excluded`、`n_ok_rate_denominator` / `n_ok_excluded`、`refusal_accuracy_denominator` 紧邻 `refusal_accuracy` 与 `n_refusal_needs_review`），并输出 `metric_formulas`（逐指标公式 + 分母）与 `metric_semantics_changed`（显式声明口径变更、指向旧口径键）。`app/eval.py` +22/−2 透传，`scripts/run_eval.py` 报告段 +78/−4。旧 json 一律可读、旧字段零改名零改值，新字段是增量；另交付只读复算通道 `reports/_tmp/rederive_p01.py`（不写文件、不调模型）。

【实现情况】`reports/评测口径审计-2026-11-15.md`（289 行）+ `reports/_tmp/audit_status_ok_crosstab.py`、`audit_breakdown.py`、`audit_crosscheck.py`（只读 json、可重跑）。产出：字段定义表（字段/代码位置/公式/分母）、三套分母的辨析、`status×ok` 独立复算、向后兼容映射（`execution_status` / `answer_status` / `correctness` / `refusal_correctness` / `citation_correctness` / `applicability_correctness` / `question_coverage` / `failure_types` / `review_required`），并明确**不得静默改写历史 json**。

**发现并改正的五处口径问题（已由 Lead 独立复算确认）**

| # | 问题 | 更正 |
|---|---|---|
| P1 | 「12/12 正确拒答」 | 实测 `refusal_ok` = `{None:95, True:5}`（jsonmode）/ `{None:98, True:2}`（full、transport），`n_refusable` 恒 12 → **已自动裁决 5/5（jsonmode）或 2/2（另两跑）全部正确**，其余 7–10 题待人工核 |
| P2 | 分类表 `refuse.ok_rate = 0.4167` | `app/judge.py` 的 `rate(lambda r: r.ok, sub)` **未剔除 `ok=None`**，同口径应为 1.0。**本轮已修**（原记为 R-02）：`ok_rate` 与 `overall_ok_rate` 同口径，旧口径保留为 `ok_rate_incl_review`，并输出 `ok_rate_denominator` / `n_excluded`。实测复核（只读复算，不调模型）：`eval-v5-full` 的 refuse 类 **0.25 → 1.0**（剔除 9、3/3）；`eval-2688-jsonmode` 的 refuse 类 **0.4167 → 1.0**（剔除 7、5/5）。守卫 `tests/test_judge_semantics.py` 13 例 |
| P3 | 18 题成因构成 | `retry_exhausted` 实 **5**、`gate:protocol_failure` 实 **7**，且漏列 T04 的 `refs:4`；合计需 5+5+7+1+1=19 才与 `ok=False` 闭合 |
| P4 | 「17/74」与 `gold_cover_rate_in_passed` | 分子同为 17、集合完全相同，但分母一个是 `ok=True`(74)、一个是 `passed∩gold非空`(70)，**不可混写** |
| P5 | 「12 道 `ok=False` 全是没作答」 | 分类成立，但 transport 跑次里 **T29/T31 是 `gate:transport_failure` 基础设施故障**，归因模型时须剔除 |

**已落盘的文档纠错**：`docs/specs/2026-11-15-交接文档-收尾.md` 改正 3 处（§3.6.5 两处 + 「能写/不能写」段 1 处）并新增 **§3.6.7 口径更正表**（P1–P5 + 三项无法复核）；`reports/答案质量人工评审-2026-11-15.md` 改正 2 处。

### 4.2 P0-2/P0-3 适用性 + 三层核验（`applicability` 线）

【实现情况】新建 `app/applicability/` 7 文件 + `app/verify/chain.py`，`app/verify/verdict.py` 加默认关挂钩：

- `conditions.py`：按**条文正文字面命中**抽条件，返回值恒为正文子串（**不生成任何法律结论**）
- `facts.py`：年龄→行为能力（18/8 分界），**16–17 岁与多年龄冲突一律记 `unknown`**，不猜
- `matcher.py`：五档判定（直接适用/辅助依据/可能相关/不适用/信息不足），**「不适用」只由硬冲突得出**
- `rerank.py`：**只重排，不删除**候选（首支直接返回输入副本，关掉时逐位等于改动前）
- `chain.py`：三层（存在性 / 适用性 / 论证一致性），**只有 ok / partial / repair 三态，无 reject**；核心结论缺支持 → `repair`/`partial` 定向修复，**不整份作废**；新增 `masking_risk` 拦截「只删引用、核心结论逐字未改」
- `audit.py` + `reports/待人工核验清单-适用性-2026-11-15.md`：**113 条候选，无结论列**

### 4.3 P0-4/P0-5/P1-1/P1-2（`gen-discipline` 线）

【实现情况】新建 `app/loop/{discipline,refusal,repair,refbudget}.py`，`engine.py` 四处接线（**未动 `Decision.transport_error` 分流语义**），`protocol.py` 仅新增 `PROMPT_V10`：

- `discipline.py`：作答前拆 `answer_type / required_points / facts / unknown_facts`，作答后做 Question Coverage（覆盖度量复用 `app.judge.text_overlap`，阈值与 `KEY_POINT_THRESHOLD` 同源，避免第二套口径）
- `refusal.py`：4 个流程 `status` → 7 个答案等级 + 机器可读 `reason_code` + `is_correct_refusal`（超范围/检索后无依据 = 正确拒答），**落日志不只进 json**
- `repair.py`：错误驱动 `DISPATCH` 映射（见 §6.2）、按缺陷签名重复检测、最大修复次数、每轮记录 `repair_plan` / `repair_outcome`
- `refbudget.py`：`max_core_refs=6` / `max_total_refs=7`，**clamp 到 `verify.max_refs`**，在 `verify` 门控（本轮实测行号 `:222`，不是旧文档的 `:208`）**之前**做确定性去重裁剪，**只删 `<ref/>` 不动正文**。⚠️ 该模块默认关，且本轮已论证**应保持默认关**：无缓解对象（全库 `too_many_refs` 触发 0 次）、`total=7` 被 clamp 成 6 实际无效、覆盖不了「《民法典》第577条」正文写法、被裁引用对三层核验不可见（详见 §3.4 与 §10 R-06）
- `protocol.py`：`PROMPT_V10` 由 v4 派生、只增「五之四、生成纪律」一节，渲染仍只走 `{{TOOLS}}`

---

## 5. 修改文件清单

【实现情况】**两轮改动分列**。上一轮（`b92c6cf` 之后的 6 个 commit，已落库）建了 `applicability/`、`verify/chain.py`、`loop/{discipline,refusal,repair,refbudget}.py` 并接进 `engine.py`，全部默认关。**本轮（尚未提交）**是在那之上修缺陷、把 P0-1 落码、并做 9 臂实测。

### 5.1 本轮改动（工作树实测 `git diff --stat`：9 改 + 3 新增测试）

| 文件 | 性质 | numstat | 目的 |
|---|---|---|---|
| `app/judge.py` | 修改 | **+341 / −3** | P0-1 落码：12 个逐题派生字段 + 逐指标分母 + `metric_formulas` + `metric_semantics_changed`；**修 R-02**（`by_category.ok_rate` 剔除 `ok is None`，旧口径留 `ok_rate_incl_review`） |
| `app/eval.py` | 修改 | +22 / −2 | 把派生字段透传到逐题记录 |
| `scripts/run_eval.py` | 修改（**仅报告/汇总输出段**） | +78 / −4 | 输出新口径字段与分母；**未动模型调用与 engine 装配** |
| `app/loop/discipline.py` | 修改 | +39 | **修「`missing_question_points` 近乎恒真」**：阻断条件收紧为只认 `decisive` 要点缺失；新增 `is_system_template()` 早退（拒答/降级/校验失败模板不是待修复答案） |
| `app/loop/protocol.py` | 修改 | +44 / −1 | **v10 纪律条款与 `CIVIL_QA_GEN_DISCIPLINE` 解耦**：新增 `v10_discipline_on()`（延迟导入复用 `discipline.switch_on()`，单一事实源）与 `resolve_render_version()`；**正文与 `tools_block` 一起退回 v4**，故纪律关时 `build_system_prompt('v10')` 整串等于 v4（3509 字符 / `ee8f1834`） |
| `app/loop/refbudget.py` | 修改 | +41 / −28 | **仅 docstring**：执行点行号表重写（12 行）、删除并改写「模型稳定收敛在 7 条」这一**无原始证据**的错误结论、补充「`total=7` 被 clamp 成 6，不存在 7 条预算」。**AST 全等证明可执行树未变** |
| `app/verify/verdict.py` | 修改 | +6 / −0 | **仅 6 行注释**：说明 `refs:N = len(report.checks)` 是信息项、门控量是 `report.ok`、真正打回写 `too_many_refs:N`。**AST 全等证明** |
| `tests/test_loop_discipline.py` | 修改 | +43 | 3 例守卫：模板答复不判结构缺陷 / 长子句未覆盖不得单独阻断（钉住本次根因）/ `decisive` 缺失仍须报 |
| `tests/test_prompt_v10.py` | 修改 | +11 | 适配「两个开关」：补「v10 但纪律关时无条款」「纪律开后才有条款」 |
| `tests/test_judge_semantics.py` | **新增** | 362 行 / **13 例** | 正确拒答不计错误答案、执行失败与法律错误分离、部分回答独立统计、`ok is None` 剔除后分母与 `n_excluded` 正确、未知项落 `unknown`、旧格式可读且入参不被改写、声明分母 = 实际分母 |
| `tests/test_prompt_v10_coupling.py` | **新增** | 276 行 / **43 例** | 「纪律关时 v10 渲染**整串等于** v4」（不是 hash）、v1–v9 两态指纹全等、默认仍 v4、`fc.activate_prompt()` 自动写 `v9` 的路径不被破坏、无 `str.format(` |
| `tests/test_refs_semantics.py` | **新增** | **10 例** | `refs:N` 是信息项（`refs:3` 与 pass 共存；6 ok + 1 悬空 → `refs:7` 且 pass、citations=6，复刻历史 T85）、打回 check 是 `too_many_refs:N`、开关关 `budget_from_env()` 返回 `None`、默认 7 被 clamp 成 6 |

### 5.2 本轮新增的报告与数据产物（`reports/` 在 `.gitignore`，提交需 `-f`）

| 文件 | 性质 | 内容 |
|---|---|---|
| `reports/eval-opt-A0-baseline-*.json` | 新增（真实模型） | 基线臂，28 题 |
| `reports/eval-opt-A0b-repeat-*.json` | 新增（真实模型） | 基线**重复臂**，12 题，用于量噪声带 |
| `reports/eval-opt-A1…A7-*.json` | 新增（真实模型，7 个） | 消融臂 |
| `reports/优化实验-逐题归因-2026-11-15.md` | 新增（376 行） | 六臂配对表、12×6 翻转矩阵、失败码归因、分级归因、`refs:N` 语义 |
| `reports/引用数量口径更正-2026-11-15.md` | 新增 | P1-1 全量取证 + 执行点新旧行号对照 + 默认值建议 |
| `reports/_tmp/rederive_p01.py` 等 3 个脚本 | 新增（**只读**） | 旧 json 派生字段复算；不写文件、不调模型、可重跑 |

> 上一轮的 `reports/{评测口径审计,适用性与三层核验,待人工核验清单-适用性,生成纪律-分级拒答-引用数量-错误驱动修复}-2026-11-15.md` 与 `app/applicability/`、`app/verify/chain.py`、`app/loop/{refusal,repair}.py` 等仍有效，本轮未改动它们。

**新增开关（全部默认关，关掉逐位等于改动前）**

| 开关 | 默认 | 作用 |
|---|---|---|
| `CIVIL_QA_APPLICABILITY` | off | 适用性重排信号 |
| `CIVIL_QA_CITATION_CHAIN` | off | 三层引用核验 |
| `CIVIL_QA_GEN_DISCIPLINE` | off | 拆解 + 覆盖校验 + 错误驱动修复 |
| `CIVIL_QA_REFUSAL_TIERS` | off | 分级拒答 reason code |
| `CIVIL_QA_REF_BUDGET` | off | 引用数量预算裁剪 |
| `CIVIL_QA_MAX_CORE_REFS` | 6 | 核心引用上限 |
| `CIVIL_QA_MAX_TOTAL_REFS` | 7 | 引用总量上限（会被 clamp 到 `verify.max_refs`） |
| `CIVIL_QA_REPAIR_MAX` | 2 | 最大修复次数 |
| `CIVIL_QA_PROMPT` | `v4` | 仅显式 `v10` 才启用新提示词 |

**无数据库迁移、无依赖变更、无 State 破坏性变更**（`RunResult` 新增 5 个字段全部带默认空值）。

---

## 6. 关键流程变化

### 6.1 答案出口：从 2 个塌缩出口到「分级」

```
改前：verdict.status == "pass" → passed ；其余 → give_up
de改后（开关开）：
  blocked / give_up / degraded  → 映射为 7 档 answer_class + reason_code
  核心结论缺支持 → repair（定向修复，最多 CIVIL_QA_REPAIR_MAX 轮）或 partial（有界部分回答）
  **不整份作废**；`masking_risk` 命中则打回，禁止用删引用来掩盖
```

### 6.2 错误驱动修复映射（实际落地表）

| 缺陷 | 动作 | 是否重新检索 |
|---|---|---|
| `missing_evidence` | `retrieve_more` | ✅ |
| `wrong_applicability` | `re_retrieve_with_constraints` | ✅ |
| `missing_question_points` | `supplement_answer` | ❌ |
| `vague_conclusion` | `regenerate_conclusion` | ❌ |
| `citation_mismatch` | `fix_citation_map` | ❌ |
| `too_many_refs` | `trim_refs` | ❌ |
| `out_of_scope` | `refuse_by_policy` | ❌ |

**只有前两类允许重新检索**；同一缺陷签名二次出现即 `repeated=True` 且不再给反馈，交回原有出口（防无效重试）。

---

## 7. 评测指标定义与计算口径（论文可直接引用）

【已验证事实】

| 指标 | 代码位置 | 公式 | 分母 |
|---|---|---|---|
| `completion_rate` | `app/judge.py:737` | `count(status=="passed")/n` | **n = 全部题** |
| `overall_ok_rate` | `app/judge.py:740` | `count(ok is True)/count(ok is not None)` | **n − ok=None**，并输出 `n_ok_rate_denominator` / `n_ok_excluded` |
| `refusal_accuracy` | `app/judge.py:755` | `count(refusal_ok is True)/count(refusal_ok is not None)` | **refusable ∩ 已裁决**，毗邻 `n_refusal_needs_review` |
| `correctness_rate`（新增） | `app/judge.py:419`（`_derive_semantics`）+ 汇总层 | `count(correctness is True)/count(correctness is not None)` | **仅实质作答题**；正确拒答不计入分子也不计入分母，差额由 `n_answered_ok_without_substantive_answer` 单列 |
| `citation_precision` | `app/judge.py:309`（`text_overlap`）、`:745` | `\|set(pred)∩set(gold)\|/\|pred\|`（均值） | precision 非 None 的题 |
| `citation_recall` | `app/judge.py:309`、`:746` | `\|set(pred)∩set(gold)\|/\|gold\|`（均值） | recall 非 None 的题 |
| `key_point_rate` | `app/judge.py:48`（`KEY_POINT_THRESHOLD=0.40`）、`:747` | `key_points_hit/total`，二元共现阈值 | kp 非 None 的题 |
| `gold_hit_rate` | `scripts/run_eval.py:364-370` | `count(passed 且 \|citations∩gold\|>0)/n` | **n** |
| `gold_cover_rate` | `scripts/run_eval.py:371` | `count(passed 且 全覆盖 且 gold 非空)/n` | **n** |
| `gold_cover_rate_in_passed` | `scripts/run_eval.py:374-376` | 全覆盖 / passed ∩ gold 非空 | **70** |
| `must_not_hits` / `must_not_rate` | `app/judge.py:749`、`:753` | 负例命中条数 / 命中率 | **n**（为 0 时须先怀疑判定失效——本轮九臂全为 0，已按此规则逐负例自测过） |
| `meta_speech_rate` | `app/judge.py:763` | 内部话语泄漏率 | **n** |
| `over_cite_rate` | `app/judge.py:764` | 超引率（`len(pred) > 3`，**阈值硬编码 3**，与 `max_refs=6` 不同源） | 应作答题（answered）；口径不一致见 §10 R-13 |

**三套分母必须分清（本项目历史上最大的误读来源）**：`n=100`（流程类）／`n−ok=None=93`（合格率类）／`passed∩gold≠∅=70`（覆盖类）；另有 `refusable∩已裁决=5`。

---

## 8. 优化前后实验结果

### 8.1 检索层：**已有一臂有效测量，结果方向为负**（2026-11-15 21:16）

【实验结果】`reports/预注册-检索层适用性重排-2026-11-15.md` 三臂（A0a 关 / A0b 关·重复 / A1 开），`scripts/retrieval_bench.py`，100 题中 **88 题**参与召回、**不经生成模型**：

| 指标 | A0a（关） | A0b（关·重复） | A1（开） | Δ(A1−A0a) |
|---|---|---|---|---|
| `recall@5` | 0.5994 | 0.5994 | 0.5729 | **−0.0265** |
| `recall@10` | 0.7169 | 0.7169 | 0.7017 | **−0.0152** |
| `mrr@10` | 0.7449 | 0.7449 | 0.7279 | **−0.0170** |
| `full_cover@10` | 0.4773 | 0.4773 | 0.4659 | **−0.0114** |

- **A0a ≡ A0b 四项逐位相同** → 噪声带严格为 0（检索层不经生成模型，随机源被排除）。因此 A1 的下降**不是抖动**。
- **A0a ≡ 历史归档基线四项逐位相同**（0.5994 / 0.7169 / 0.7449 / 0.4773）→ 「开关关掉时接线未改变检索行为」获得 88 题真实外部证据，而不只是单测断言。
- 逐题翻转：`full_cover@10` **net = −1**（`hit→miss` = **T46**）；`recall@10` **net = −2**（T14、T94）。变化题仅 3/88。
- **最要紧的一条：T46 反而变差** —— A0a `R@10=1.0 / cover=1 / missed=[]` → A1 `R@10=0.5 / cover=0 / missed=['《民法典》#第1200条']`。即 **P0-2 这条线的动机案例，在开关打开后被自己的降权信号挤出了 top_k**。
- 分题型：`single` R@10 0.6684→0.6510、cover 19→18；`multi` 与 `cross` 完全不变。
- 判定（预注册 §5）：`net(A1−A0a) = −1 < 0` → **未观察到改善**；更准确地说，是**可测退化**。主辅指标同向（均为负）。
- **结论：`CIVIL_QA_APPLICABILITY` 必须保持默认关。** 在 113 条人工核验标注补齐之前，其 `NOT_APPLICABLE` 只由「条文正文行为能力词 × 题面年龄」一条规则得出，误伤成本高于收益。

### 8.1b 问答层：**已跑 11 臂真实模型，未观察到超过基线的收益**（另有 A9–A11 三轮单题探针）

【实验结果】全部为真实模型调用（`nvidia/nemotron-3.5-bolt-e4b`，`temperature=0.0`），同语料（`data/index/` 2688 条 / 11 部法）、同检索参数、同 seed=42。样本固定 12 题：`T02,T04,T05,T06,T08,T09,T16,T46,T49,T56,T57,T64`。**串行执行**——并发会互相限流并把传输失败混进数据（A5 里那次 `gate:transport_failure` 即是证据）。

| 臂 | 变量 | n | passed | completion | gold_hit | gold_cover | kp_in_passed | exec_fail | 法律答案错误 |
|---|---|---|---|---|---|---|---|---|---|
| A0 | 六开关全关 + v4（12 题子集投影） | 12 | 11 | 0.9167 | 0.7500 | 0.1667 | 0.2955 | — | 0 |
| **A0b** | **同上，重复第二次** | 12 | **10** | 0.8333 | 0.7500 | **0.3333** | 0.2750 | — | 0 |
| A2 | 仅 `v10` | 12 | 6 | 0.5000 | 0.5000 | 0.2500 | 0.2500 | 0.5000 | 0 |
| A3 | 仅四开关 + v4 | 12 | 7 | 0.5833 | 0.5833 | 0.1667 | 0.1786 | 0.6667 | 0 |
| A4 | `v10` + `JSON_MODE=1` | 12 | 9 | 0.7500 | 0.6667 | 0.1667 | 0.2778 | 0.2500 | 0 |
| A5 | 四开关 + v4 + `JSON_MODE=1` | 12 | 4 | 0.3333 | 0.3333 | 0.0000 | 0.4375 | 0.6667 | 0 |
| A6 | A5 + 覆盖判定修复 | 12 | 8 | 0.6667 | 0.6667 | 0.1667 | 0.3125 | 0.5000 | 0 |
| A7 | 四开关 + `v10` + `JSON_MODE` + 覆盖修复 + v10 解耦 | 12 | 7 | 0.5833 | 0.5000 | 0.0833 | 0.2143 | 0.5000 | 0 |
| **A8** | **A7 + R-11 修复**（唯一变量；`prompt_fingerprint` 与 A7 同为 `8eae43e2` / 4179 字符） | 12 | **8** | 0.6667 | 0.5833 | 0.0833 | 0.2500 | 0.3333 | 0 |
| **A12** | **A8 + 两处判定层修复**（`故` 词边界 + 继承双向，另加 `CIVIL_QA_CHAIN_INHERIT=1`；`prompt_fingerprint` 仍 `8eae43e2` / 4179 字符） | 12 | **8** | 0.6667 | 0.5833 | 0.1667 | 0.2188 | 0.3333 | 0 |
| **A12b** | **A12 同配置重复第二次**（代码一行未改） | 12 | **11** | 0.9167 | 0.8333 | 0.2500 | 0.2955 | 0.0833 | 0 |
| **A12c** | **同配置重复第三次** | 12 | **12** | 1.0 | 0.8333 | 0.5000 | 0.3542 | 0.0 | 0 |
| **A12d** | **同配置重复第四次** | 12 | **11** | 0.9167 | 0.7500 | 0.5000 | 0.2727 | 0.0833 | 0 |
| **A13** | **A12 + `no_citation` 补救提示列出可引条文清单**（唯一变量；`prompt_fingerprint` 仍 `8eae43e2` / 4179 字符） | 12 | **11** | 0.9167 | 0.7500 | 0.1667 | 0.2955 | 0.0833 | 0 |
| **A13b** | **A13 同配置重复第二次**（代码一行未改） | 12 | **10** | 0.8333 | 0.7500 | 0.2500 | 0.3500 | 0.1667 | 0 |
| **A14** | **A13 + 按 attempt 升级补救指令**（第 2 次起点名「上一轮正文 N 字符 / 证据池 M 条」+ 三条硬指令；`prompt_fingerprint` 仍 `8eae43e2` / 4179 字符） | 12 | **11** | 0.9167 | 0.7500 | 0.4167 | 0.2045 | 0.0833 | 0 |
| **A14b** | **A14 同配置重复第二次**（代码一行未改） | 12 | **9** | 0.7500 | 0.5833 | 0.1667 | 0.3056 | 0.2500 | 0 |
| A1 | 四开关 + `v10`（未修任何缺陷） | 12（整臂 28） | 2（整臂 13） | 0.1667（整臂 0.4643） | 0.1667 | 0.0833 | 0.1250 | 0.7500 | 0 |

> A0 的 12 题子集值由 Lead 从 `reports/eval-opt-A0-baseline-2026-11-15.json` 的 `rows` 按 `scripts/run_eval.py::_add_quality_tiers()` 的同一公式手算（`gold_hit` 9/12、`gold_cover` 2/12、`kp` 分母 11），与 `arm-analysis` 的独立复算逐位一致。A1 单列是因为它同时开 v10 与四开关，与 A2/A3 非同分母。

**噪声带（本轮最重要的方法论产出）**：A0 与 A0b **什么都没改**，`passed` 差 1 题（11→10），`gold_cover_rate` 从 0.1667 跳到 0.3333（2 题）。因此：

- **`passed` 的噪声带 ≥ ±1 题（±8.3pp）**。A6(8) 与 A7(7) 的 1 题差**不可作为结论**；A2(6)、A3(7)、A7(7) 三者互相**不可分**。
- **`gold_cover_rate` 在这套样本上不能用于单臂比较**：基线自身就跳 0.1667，比多数臂间差还大。本报告此前对 A5 的 `0.0`、A7 的 `0.0833` 的负面解读**全部撤回**。
- `gold_hit_rate` 在两次基线重复里**逐位相同（0.7500）**，方向可信度相对最高；但只重复了 1 次，不能宣称噪声为 0。
- 唯一越出噪声带的判读：**A7(7/12) 比 A0(11)/A0b(10) 低 3–4 题** → 方向上判定「四开关 + v10 这组叠加在本模型上未观察到超过基线的收益」。

> **⚠ 2026-11-16 重大更正：±1 题噪声带只属于基线配置，不能外推。**
>
> 上面那条「±1 题」是由 **A0 vs A0b（六开关全关 + v4）** 两次重复量出的。做完这套修复后，我用**同一份代码、同一配置**（四开关 + `v10` + `JSON_MODE` + `CIVIL_QA_CHAIN_INHERIT=1`）连跑三次：
>
> | 运行 | n_passed | gold_hit | gold_cover | kp_in_passed |
> |---|---|---|---|---|
> | A12 | 8/12 | 0.5833 | 0.1667 | 0.2188 |
> | A12b | 11/12 | 0.8333 | 0.25 | 0.2955 |
> | **A12c** | **12/12** | **0.8333** | **0.5** | **0.3542** |
>
> 六次运行 `n_passed` 分别是 **8 / 11 / 12 / 11 / 11 / 10**（mean = 10.5，min 8，max 12），**跨度 4 题（±33pp）**，且 `prompt_fingerprint` 六次都是 `8eae43e2` / 4179 字符（配置一致性可自证）；丢分的题号每次都在换（A12 丢 T04/T06/T08/T49，A12b 丢 T05，A12c 全过，A12d 丢 T16，A13 丢 T05，A13b 丢 T09/T49）。**「<100 字符塌缩答案」的题数也没有随补救提示清单化下降**：修复前 A12/A12b/A12c/A12d = 4 / 1 / 0 / 1（mean 1.5），修复后 A13/A13b = 1 / 2（mean 1.5），两者分不开 —— 故「把可引条文列进提示」这一改动**未获得数据支持**，只能说它不放松校验、成本中性，不能说它有效。\n>\n> **机制取证（`reports/_tmp/a13_collapse.py`，零模型配额）**：塌缩那几轮的 `no_citation_rescue` 事件是 `(attempt, evidence, offered) = (1,31,12) (2,31,12) (3,31,12) (4,31,12)`（T05）与 `(1,28,12) … (4,28,12)`（T09），四次 verify 全是 `['refs:0','no_citation']`。即**证据池非空、清单确实发出去了，模型仍连续四轮交零引用答案**。故此前假设「旧提示不列可抄目标，所以抄不到」**被证伪**，真实形态是「给了也不改」。据此下一层修法改为**按 attempt 升级指令**（第 2 次起点名「上一轮正文只有 N 字符、证据池已有 M 条」，要求先检索、按骨架展开、正文不少于 200 字），第 1 次不升级以保持旧行为逐位相同；效果由 A14 复测判定。
>
> **A14 / A14b 复测结果：否定。** 唯一变量＝按 attempt 升级指令，八次同配置运行的代码级事实对照为 —— 塌缩题数（答案 <100 字符）升级前 4 / 1 / 0 / 1 / 1 / 2（mean **1.50**）→ 升级后 1 / 3（mean **2.00**）；`avg_tokens` mean **10,501 → 13,172（+25%）**；`n_passed` 11 / 9 均落在 4 题抖动带内。即这一层**既没减少塌缩，成本还上升了**，故记为「已实现、未获数据支持」，不记为改善，也不据此回滚（它与首次打回逐位相同、不放松校验，回滚收益为零）。
>
> **同时纠正一处我自己的度量缺陷**：`reports/_tmp/a14_compare.py` 第 3 节统计「`rows` 的 checks 里以 `no_citation` 开头的行数」，八次运行**全是 0**。这不是「没有零引用」，而是塌缩题最终落盘的 `checks=['retry_exhausted']` 覆盖了中间态的 `no_citation` —— 该列是无效度量，不能当证据。真实口径只能读轨迹（某轮 `verify` 的 checks 含 `no_citation` = 一次零引用轮次，配合 `no_citation_rescue` 的 `offered / evidence / prev_chars` 看系统当时给了什么），已另写 `reports/_tmp/collapse_rounds.py` 按此口径重数。
>
> **轨迹口径重数后的两个结果（一个结论、一个自我纠正）：**
> 1. **形态纠正（关键）**：A14 里 T09 的零引用轮次是 **8/8**（两个 session 各 4/4 全零引用），A14b 是 16/18，与升级前同形态；而 `no_citation_rescue.prev_chars` 是 **226 / 232 / 29 / 34**，不是 6。也就是说塌缩的真实形态是「**200+ 字的实质论证，但通篇一个条号都不写**」，不是「答案被压成一句话」。故 `escalation_block()` 里那条「正文不少于 200 字」**针对错了对象** —— 它本来就有 226 字；真正缺的是「每条规范性论断必须挂出证据池里的条号」。这一条作为下一层修法的依据，不当作已解决。
> 2. **度量缺陷（我自己的）**：旧脚本用「按题面匹配 → 取最近 2 个 session」，而轨迹是所有运行累积的，于是 A13b 与 A14 输出了**同一个** T09 session id（`ce63f6d1d0bc`）、rescue 元组逐位相同 —— 两次不同运行不可能同 session，证明「最近 N 个」会跨运行串台。因此上一版「升级前塌缩数 mean 1.50 → 升级后 mean 2.00」这一对比**口径不可靠，不作证据**。修法：改用 `(start.question 精确匹配, final.tokens == row.tokens)` 双条件确定性配对（`reports/_tmp/collapse_by_tokens.py`），不依赖时间窗也不依赖「最近 N 个」。**实物证据已按修正口径重述（上一条的 8/8 撤回）**：确定性配对后，A14 里 T09 是 `tokens=36351 / rounds=7 / 零引用轮次 4/4`（此前 8/8 是跨运行串台的产物）；A14b 的 T05/T06/T09 各 4/4。
>
> **两种塌缩形态在修正口径后同时可见，且互不相同**：
> - **短塌缩**：A14b 的 T05 `prev_chars=34`、T06 `prev_chars=29`（分布 29–40）—— 属「答案被压成一句话」；
> - **长塌缩**：A14 的 T09 `prev_chars=226 / 232 / 295 / 315`（中位 263.5）—— 属「200+ 字实质论证，但通篇一个条号都不写」。
>
> 故 `escalation_block()` 里「正文不少于 200 字」对**长塌缩针对错了对象**（它本来就有 226 字），只在短塌缩上说得通。下一层修法必须按形态分流：短塌缩要骨架 + 长度下限，长塌缩要「逐条规范性论断挂出证据池里的条号」。
>
> **真实正文取证（2026-11-16，零模型配额，直接读轨迹的 `submit_answer` 正文）**：
> - 长塌缩 A14/T09（tokens=36351）：四轮 **226 / 232 / 295 / 315 字**，`extract_refs()`=0、`has_tiao=False`（连「第」字都不出现），而「结论 / 依据 / 适用分析 / 责任后果 / 例外与限制」结构齐全 —— 讲得像样，**通篇零条号**；
> - 短塌缩 A14b/T05（39,187）、T06（41,239）：**34 / 34 / 34 / 40 字**与 **29 / 29 / 29 / 29 字**，四轮**逐字相同**。
>
> 据此落码：`engine.py` 新增 `LONG_COLLAPSE_CHARS = 100`，`escalation_block()` 按 `prev_chars` 分流 —— 长塌缩改成「缺的不是篇幅，而是一个条号都没有：逐条检查依据/适用分析/责任后果句、照抄证据池 `<ref id="…"/>`、不要为了凑长度重写全文」；短塌缩保留骨架 + 200 字下限。守卫 `tests/test_no_citation_rescue_message.py` 增两例（长形态不得出现「不少于 200 字」；短形态不得出现长形态措辞）。**这是新假设，效果待复测判定。**
>
> **配对覆盖率必须一并披露**：八次运行里确定性配对（题面精确相等 + `final.tokens == row.tokens`）成功 **6–9 / 12** 题（未匹配多为 T56/T57/T64 这类同 tokens 或跨运行重复），故以上零引用轮次与 `prev_chars` 分布是**已配对子集**的事实，不得当作全量事实引用。
>
> **按修正口径重数后的分型结论（`reports/_tmp/collapse_by_tokens.py`，`(题面, tokens)` 双条件配对）**：塌缩有**两种形态同时存在** —— A14 的 T09 `prev_chars` **226 / 232 / 295 / 315**（tokens 36,351、rounds 7）、零引用轮次 4/4；A14b 的 T05 / T06 / T09 `prev_chars` **29 / 34 / 40**（tokens 39,187 / 41,239 / 36,331，均 7 轮）、各 4/4 零引用。前者是「226–315 字实质论证但通篇零条号」，后者是「被压成结论句」。而 `escalation_block()` 一律要求「正文不少于 200 字」，**对前者是打偏**（它本来就有 226 字，模型读到已达标就不会补条号）—— 这与 A14/A14b「塌缩未减少、`avg_tokens` 反涨 25%、T09 跑到 7 轮 36k token」一致。已改为**按 `prev_chars` 分型诊断**（≥120 字明说「写得短不是问题，被打回的唯一原因是一个 `<ref/>` 都没有」；否则说「被压缩成了结论句」），共同指令改为「**不要重写论证，只做插入**」，并配分型守卫。效果待 A15 判定。因此：
>
> 1. **「±1 题噪声带」只适用于六开关全关 + v4 的基线**，在「四开关 + v10 + 继承开」这个配置上不成立；该配置的实测运行间抖动至少 **±4 题**。
> 2. 本轮此前**所有**基于 ±1 题的臂间判读（A6 vs A7、A12 vs A8、以及 A12 的 4 上 4 下配对）**全部落进新噪声带内，均不能作为结论**。
> 3. 据此，本报告 §10 R-01 的「A7 7/12 明显低于基线、结论为负」这一定性**降级**为「方向可疑、需重复验证」——4 题差虽仍大于 A0 的抖动，但本配置自身就能抖 4 题，单次运行不足以支撑强负向结论。
> 4. 反过来，**A12c 的 12/12 名义高于 A0 的 11/12，同样不能写成「超过基线」**：它落在同一抖动带内，且只有 4 次重复、无置信区间。
> 5. **能判读的只剩代码级事实**：`repeated_answer` 频次 A7 5 次 → A8 1 次 → A12/A12b **0 次**；T46 由 19 次全 give_up（5 轮 / 19.7–25.2k token / 84 字符模板）变为多次首轮 pass（2 轮 / 约 6k token / 540–749 字符实质作答）。这两条不受单次运行抖动影响。

【已验证事实】不受噪声影响的证据（代码级 / 轨迹级）：

1. **`gate:protocol_failure` 归零**：A2 **4 次**（T05/T08/T09/T49）→ A4 **0 次**（只多开 `JSON_MODE`，prompt 指纹同为 `8eae43e2`）→ A6/A7 亦 0 次。T05 的轨迹探针拿到两次相邻 `decision_invalid`，报同一 `Expecting ',' delimiter` 列号（1028 / 1001），`raw_head` 前缀逐字相同 —— 确定性畸形 JSON，不是法律判断失败。
2. **`structure:missing_question_points` 归零**：A1 **18/28**、A3 **7/12**、A5 **8/12** → **A6 0、A7 0**（覆盖判定收紧后）。它此前经 `repair.DISPATCH` 映射成 `supplement_answer`（`needs_new_evidence=False`），把预算烧在不可能改好的重写上，正是 P1-2 明令禁止的「无差别重试」。
3. **A7 剩余 5 道失败全部是 `repeated_answer`**（T04/T06/T08/T49/T64，`answer` 长度同为 113，即同一句系统模板答复），`gate` 档只剩 1 次且落在 passed 题上。瓶颈已从「三处实现缺陷」转为「收口条件把自己可修的缺陷判死」；**2026-11-16 已修**（`no_citation` 从「不可修」摘出，见 §10 R-11、§14.1 第 4 条），净效应由 A8 臂实测判定，未跑出前不写成「已改善」。
4. **九臂的法律答案错误一律为 0 题**（`n_legal_answer_error=0`，`correctness_rate=1.0` 但分母塌缩为 19/10/6/7/9/4/8/7）。旧口径会把「没答完」记成「答得差」，这正是 P0-1 语义分离的价值；但 **`correctness_rate=1.0` 不能当作「模型答得对」的证据**，它只在存活题上计算。
5. **`degraded` 的降级文案被当作答案正文落盘**（长度 84 / 113 / 169 / 235），旧口径下会污染 `kp` / `citation` 均值。新口径用 `no_substantive_answer` 与 `execution_failure` 把这类切开（A1：`no_substantive_answer` 13 题、`correctness_rate` 分母由 19 缩到 10）。
6. **R-11 修复的配对证据（A8 vs A7，同 12 题、逐位同配置）**：`repeated_answer` **5→1**、**5 上 4 下**。上翻正是 T04/T06/T08/T49/T64（A7 里 `repeated_answer` 的全部受害题，答案由 113 字符引擎模板变为 316–433 字符实质作答），T64 由 12 轮 / 45,869 token 降到 5 轮 / 14,348 token；下翻 T02/T09/T16（→ `retry_exhausted`，token 反涨 20,618 / 22,218 / 18,956）与 T46（→ 第二种 `repeated_answer`：收口那轮打回已无任何具体原因，是本次修法覆盖不到的形态）。净 **+1（7→8）落在 ±1 题噪声带内**，故**不判为「已改善」**；`execution_failure_rate` 0.5000→0.3333、`n_gate_failure` 1→0、`gold_hit_rate` 0.5000→0.5833、`gold_cover_rate` 两臂同为 0.0833（本就不用于单臂比较）。配置一致性自证：`prompt_version=v10`、`prompt_fingerprint=8eae43e2`、`prompt_chars=4179` 与 A7 逐位相同。**轨迹取证当前不可达**：`run_eval` 传 `trace_dir="logs/eval"`，但 A8 行内 `trace_path` / `session_id` 均为 `None`，故 T02/T09/T16 的掉头只能记「不可判」，不得反推。

7. **A12 vs A8 配对证据（同 12 题、逐位同配置）**：**4 上 4 下，净差 0 题 → 按 ±1 题噪声带判为不可判**。上翻 T02/T09/T16/T46；下翻 T04/T06/T08/T49。逐题量级：T46 由「5 轮 / 23,661 token / 113 字符引擎模板 / `repeated_answer`」变为「**2 轮 / 6,018 token / 540 字符实质作答 / passed**」；T02 5 轮 20,618 → 2 轮 5,866；T09 22,218 → 6,185；T16 18,956 → 5,610。反向的代价同样真实：T04 6,056 → 20,718、T06 10,273 → 23,564、T08 5,699 → 21,041、T49 5,755 → 24,197，四题全部变成 `retry_exhausted`、5 轮、84 字符模板。`avg_rounds` 3.58→3.42、`avg_tokens` 12,977→12,639（均值改善来自上翻题的节省，掩盖了下翻题的多花）。
8. **A12 的代码级频次（不受单题噪声影响）**：`check` 前缀计数 A8 `{refs:8, retry_exhausted:3, repeated_answer:1}` → A12 `{refs:8, retry_exhausted:4, structure:3}`。即 **`repeated_answer` 归零（1→0）**、失败全部收敛为 `retry_exhausted`，且首次出现 `structure:*`（诊断项，已由 `judge.failure_kind()` 归 `info`）。这是继 A8（5→1）之后第二个 `repeated_answer` 归零台阶，且来自**判定层**而非收口层。
9. **未决问题（下一批证伪）**：4 道下翻题是否由本次判定层修复（`is_conclusion_sentence()` 改变核心句选择、继承双向改变 support 判定）造成，尚未证实。已写只读取证脚本按 session 关联抓取它们的 `verify` 序列（`decision` / `verify` 事件无 `meta.eval_id`，只能用 `start.question` 与题集精确匹配），跑出后再决定是收窄修复还是承认其对某些形态不利。**在证伪前不写成「判定层修复无效」，也不写成「已改善」。**

   **→ 已证伪（2026-11-16，只读取证脚本 `reports/_tmp/a12_downflip.py`，零模型配额）**：按 `start.question` 与题集精确匹配把 session 关联起来（`decision` / `verify` 事件没有 `meta.eval_id`），逐题取最近 2 个 session 的 verify 序列，`check` 前缀计数为 —— T04 `{refs:5, no_citation:4}`、T06 `{refs:6, no_citation:4}`、T08 `{refs:5, no_citation:4}`、T49 `{chain:8, refs:5, dangling_stripped:4}`；上翻侧 T02 `{refs:5, no_citation:4}`、T09 `{refs:5, dangling_stripped:4}`、T16 `{refs:5}`、**T46 `{refs:2}`（两次均 `a1/pass`、2 轮、6,018 / 6,182 token）**。结论：**4 道下翻题没有一道是 `chain:repair` 造成的** —— 3 道是 `no_citation`（模型本轮整篇零引用，5 轮 20.4–23.6k token 后 `retry_exhausted`），1 道是悬空引用被剥离且结论未改触发 `chain:masking_risk`（防掩盖纪律）。这两类都属模型输出形态，与 `is_conclusion_sentence()` / 继承双向无因果。故这组判定层修复**不应收窄或回退**；但净差 0 题仍按预注册规则记「不可判」，不写成「已改善」。**下一层缺口已可命名**：`no_citation`（整篇零引用）是生成侧问题，`chain` 层修不到它 —— 这与 T46 类「依据句自身没过存在性」是两条不同的线，不能混做。

### 8.2 基线（**本轮之前已归档，非本轮产出**，仅作对照锚点）

【实验结果】

| 指标 | full（基线） | jsonmode | transport |
|---|---|---|---|
| `completion_rate` | 0.75 | 0.77 | **0.86** |
| `overall_ok_rate` | 0.7444 | 0.7957 | **0.8667** |
| `gold_hit_rate` | 0.56 | 0.57 | **0.66** |
| `gold_cover_rate` | 0.16 | 0.17 | 0.15 |
| `key_point_rate` | 0.1985 | 0.219 | **0.262** |
| `citation_precision` | 0.3665 | 0.3376 | 0.3567 |
| `citation_recall` | 0.4612 | 0.4593 | 0.4849 |
| `must_not_hits` | 0 | 1 | **0** |

**口径警告**：`completion_rate` 是**流程完成率，不是准确率**（`app/judge.py:737` 只统计 `status=="passed"`，不含任何正确性判据）。任何场合不得写成「问答准确率 0.86」。

**其它已归档测量（非本轮）**：JSON 语法非法率 15.24%（41/269）→ 0.00%（0/329）；二跳扩展 88 题 recall@10 0.7169→0.7263、full_cover@10 0.4773→0.4886；FC `fc_ok` 0% → 90.7%。

---

## 9. 重点回归用例：**本轮已重跑，结果如下**

【实验结果】A7 臂（四开关 + `v10` + `JSON_MODE` + 覆盖判定修复 + v10 解耦）逐题实测；基线取 A0（28 题臂，含全部回归题）与 A0b（同配置重复）。`gold 交集 = |citations ∩ gold|`。

| 用例 | 问题类型 | 基线（A0 / A0b） | A7 实测 | 判定 |
|---|---|---|---|---|
| **T46** | 条文适用性 | A0 `passed`/`ok=True`、kp 0.75、gold 交集 **0/2**（引 4 条无一为 gold） | `passed`/`ok=True`、kp 0.75、gold 交集 **0/2**（引 3 条无一为 gold），且带 `structure:vague_conclusion` | **未改善** |
| **T09** | 问题覆盖/答非所问 | A0 `passed`、kp 0.50、gold 交集 **1/3** | `passed`、kp 0.50、gold 交集 **1/3** | **未变化** |
| **T04** | 结论明确性 | A0 `passed`、`ok=True`、kp 0.5、gold 交集 1/3 | **`give_up`**（`repeated_answer`，答案被换成 113 字符模板） | **变差**（见下方限制 2） |
| **T05** | 核心论证依据 | A0 `passed`、kp **0.00**、gold 交集 1/2 | `passed`、kp **0.00**、gold 交集 1/2 | **未改善** |
| **T78** | 范围守卫 | 28 题臂内：`blocked` + `ok=True`（**正确行为**） | 12 题子集**不含 T78**，本轮未复测 | **未复测** |

**必须同时读的三条限制**：

> **R-11 已于 2026-11-16 修复**（`no_citation` 被误列「不可修」，提前收口抢占 `no_citation_rescue`；见 §10 R-11、§14.1 第 4 条）。本表 A7 列仍是**修复前**的实测，按原样保留不改写。
>
> **A8 已跑出**：T04/T06/T08/T49/T64 **全部 `passed`**（316–433 字符实质作答），T02/T09/T16 变 `retry_exhausted`，T46 变第二种 `repeated_answer`；净 +1 落在 ±1 题噪声带内，故本表任何一格都**不改为「已改善」**。

1. **n=12 单跑**：任何 ≤1 题的差异都落在噪声带内（§8.1b）。上表的「未变化 / 未改善」只表示**没有观察到越出噪声带的改善**，不等于「已证明无效果」。
2. **T04 的「变差」要谨慎读**：A0 里它 `passed` 但 `ok=True`、kp 0.5；A7 里直接 `give_up`。这是**收口机制换了**（`must_not` 不再触发，改由 `repeated_answer` 终止），不代表法律结论更差——它已不再产出结论。这一格的正解是修 R-11，不是调提示词。
3. **T46 的 0/2 是最要紧的一格**：本轮四处修复（v10 解耦、覆盖判定、P1-1 口径更正、P0-1 语义）**没有一条触及「条文是否适用于本案事实」**。该层由 R-07 承担，而 `applicability_correctness` 仍恒为 `unknown`，故本报告**无法报告法条适用性正确率**。

**禁止事项已核实**：`grep 'T04\|T05\|T09\|T46\|T78' app/` 命中 8 处，**全部位于注释或 docstring**，未见作为条件判断的代码行 —— 未在正式代码中为这些题号加特判。

---

## 10. 未解决问题与风险

【已验证事实 / 实验结果 / 待验证假设】按严重度重排（2026-11-15 实测后更新）：

| # | 问题 | 证据 | 状态 |
|---|---|---|---|
| **R-01** | **「四开关 + v10」未观察到超过基线的收益**：A7 = 7/12，低于 A0 的 11/12 与 A0b 的 10/12（差 3–4 题，超出 ±1 题噪声带） | 【实验结果】§8.1b | **已实测，结论为负** |
| **R-11** | **`repeated_answer` 收口（已修）**：A7 剩余 5 道失败（T04/T06/T08/T49/T64）全部是它，`answer` 长度同为 **113**、正文即引擎自己的 give_up 模板 → 是**提前收口覆盖了答案**，不是模型反复吐模板 | 【已验证事实·已修】根因是 `engine.py` 原 `_generic = {"no_citation","empty_answer","no_answer_claim"}` 把**唯一带专用补救动作**的 `no_citation` 当成「不可修」，提前收口抢在 `no_citation_rescue` 之前 return；修法为单点判据 `REPEAT_UNRECOVERABLE_CHECKS = {"empty_answer","no_answer_claim"}` + 纯函数 `repeat_is_unrecoverable()`，配 `tests/test_loop_repeat_guard.py` 4 例与 `tests/test_engine.py::test_zero_citation_repeat_is_rescued_before_give_up`（`review_reject` 剧本逐轮交同一零引用答案） | **已修，A8 实测：`repeated_answer` 5→1、配对翻转 5 上 4 下、净 +1 落在 ±1 噪声带内 → 不判为「已改善」**（A7 的 7/12 < 基线 11/12 这一负向结论不因本次修复而改变；A8 的 8/12 仍低于 A0 的 11/12） |
| **R-12** | **运行间抖动远大于此前估计（本轮最重要的方法论更正）**：同配置（四开关 + `v10` + `JSON_MODE` + `CHAIN_INHERIT=1`）四次重复分别为 **8/12、11/12、12/12、11/12**（mean≈10.5），跨度 **4 题（±33pp）**；而 A0 vs A0b 的「±1 题」只适用于六开关全关 + v4 的基线 | 【实验结果】§8.1b 更正块（四次运行的 `prompt_fingerprint` 均为 `8eae43e2` / 4179 字符，配置一致性可自证；丢分题号每次都在换） | **已量化，且推翻了此前所有基于 ±1 题的臂间判读**：A6 vs A7、A12 vs A8、A12 的 4 上 4 下配对全部不可判；A7「明显负向」降级为「方向可疑」；A12c 的 12/12 也不得写成「超过基线」。须 ≥5 次重复或扩到 100 题才能下强结论 |
| **R-13** | 评测侧 `over_cite_rate_last_turn` 阈值**硬编码 3**（`scripts/run_eval.py:547/579`），与 `max_refs=6` 不同源 | 【已验证事实】本轮**只记录未改**（改它属行为变更） | 口径不一致 |
| R-02 | ~~`by_category.ok_rate` 不剔除 `ok=None`~~ **本轮已修** | 现 `ok_rate` 与 `overall_ok_rate` 同口径，旧口径保留为 `ok_rate_incl_review` 并输出 `n_excluded`；`tests/test_judge_semantics.py` 13 例 + `reports/_tmp/rederive_p01.py` 复算（v5-full refuse 类 0.25→1.0） | **已闭合** |
| R-03 | 适用性重排已接入检索管线，但**收益为负**（88 题四项全降、T46 `cover` 1→0） | 【实验结果】§8.1 | 保持默认关 |
| R-04 | `wrong_applicability` 修复动作**只有骨架**，无生产来源 | 依赖适用性信号，而该信号实测为负 | 未变 |
| R-05 | ~~`PROMPT_V10` 从未跑过真实题~~ **本轮已跑 A2/A4/A7**，并修好其与开关的耦合 | 纪律关时 `build_system_prompt('v10') == build_system_prompt('v4')` 整串相等（3509/`ee8f1834`）；纪律开 4179/`8eae43e2` | **已闭合** |
| R-06 | ~~`max_total_refs=7` 依据是打回分布~~ **该依据已被证伪**：全库 19 个 `reports/eval-*.json` 中 `too_many_refs` 触发 **0 次** | 默认 7 被 clamp 成 6，实际不存在「7 条预算」 | **口径更正** |
| **R-14** | **`too_many_refs` 在 `v10 + 四开关` 臂上反复触发，「无缓解对象」的旧理由已被推翻**：A9 rerun2 两次 `refs:7 + too_many_refs:7`；A10 run3 出现 `refs:10 + too_many_refs:9` 并**稳定卡在 9 条**（不是交替，`_arbitrate()` 按设计不触发）→ `answer_repeated` | 【已验证事实】关键：`CIVIL_QA_REF_BUDGET` 在这批探针里**一直是开着的**（`reports/_tmp/probe_one.py` 的 `SWITCHES` 含 `CIVIL_QA_REF_BUDGET=1`），却仍超限 —— 因为 `refbudget` 只删 `<ref id/>` 标签，而门控数的是 `extract_refs()` 抽到的**全部写法**（含「《民法典》第577条」正文写法、含同一法条重复出现）。故旧表述「保持默认关（无缓解对象）」**在开启作答层开关后不成立** | **已修（2026-11-16）**：门控改为按 `ref.id`（法名+条号）保序去重后再与上限比较；`refs:N` 仍记录全部写法（信息项不变），`blocking`/`dangling` 仍在门控之前分流。**A11 实测：16 次 verify 里 `too_many_refs` 归零**（A9/A10 的 `:7`/`:9` 与「稳定卡 9 条」形态全部消失）。守卫 `tests/test_refs_dedup_gate.py` 5 例 |
| R-07 | 引用正确性**仍无自动指标**：`gold_hit_rate` 只算「引到几条」，不算「引的是不是应当适用的那条」 | `applicability_correctness` 在 `app/judge.py::_derive_semantics` 里**恒为 `unknown`**，本轮无任何数据产出 | 未变（**关键缺口**） |
| R-08 | 跨法能力**无作答层指标** | 8 道 `cross` 题 gold 全在《民法典》内 | 未变 |
| R-09 | `must_not` 否定式表述约 7.5% 字面漏检 | 负例自测 185/200 | 未变 |
| R-10 | 仓库**无任何 remote** | 不能断言「未 push」，只能说 commit 全在 `refs/heads/main` | 未变 |

**反事实守卫的真实强度（如实记录，本轮再添两条）**

1. `applicability` 线早前发现：**单独删除 `verdict.py` 外层开关分支不会使测试变红**（`chain.py` 内层仍在挡），必须三层同时中和才出现 3 failed。教训：**反事实守卫要证伪整条通路，不是证伪单个 `if`。**
2. 本轮 `refs-budget` 用**剥掉 docstring 后 `ast.dump` 全等**证明「只改注释」而非靠人眼看 diff（`verdict.py` AST 相同 = True、`refbudget.py` = True）。教训：**「行为零改动」应机器证明，不应口头声明。**
3. 本轮 `prompt-coupling` 用**整串字符串相等**（不是 hash）钉住「v10 纪律关 ≡ v4」，并额外核对 `tools_block` 也随版本一起退回——否则 v10 仍比 v4 多 74 字符（`dimensions` 可选参数），「逐字相等」不成立。教训：**版本号与工具块必须一起解析。**

**两条工程环境教训（会再次踩到，故留档）**

- **两条线并行落码时，全量门禁的瞬时红不能当回归读**：`refs-budget` 首次全量在收集阶段中断于 `tests/test_prompt_v10_coupling.py:43`，根因是 `protocol.py` 正被另一线改写、`resolve_render_version` 尚未出现；符号齐后重跑即绿。
- **`win_bash` 是持久 shell**：`prompt-coupling` 阶段 1 的 `export CIVIL_QA_GEN_DISCIPLINE=1` 未清，导致首次全量 2190 passed / 1 failed（`test_pipeline_and_loop_are_interchangeable`，多出 `answer_frame`/`coverage`——引擎侧纪律被打开的正常产物）。**跑批与全量门禁前后必须 `unset CIVIL_QA_GEN_DISCIPLINE CIVIL_QA_PROMPT CIVIL_QA_JSON_MODE CIVIL_QA_FC`。**

---

## 11. 法律元数据待人工核验清单

【人工审核事项】**未生成任何法律结论性元数据。**

- 清单：`reports/待人工核验清单-适用性-2026-11-15.md`，**113 条候选**，列为「条文 id / 字面命中条件 / 指引性条文 / **人工核验结论（空列）** / 核验人 / 备注」
- 生成方式：仅从**条文正文字面**抽取条件词（如「行为能力」「构成要件」），**不推断适用关系**
- 待填结论域：`直接适用 / 辅助依据 / 可能相关 / 不适用 / 信息不足`
- 语料 11 部法**均无结构化适用条件字段**（已核实 `articles.jsonl` 字段清单），故无法自动生成
- 待核验重点（由 T46 形态导出）：第1199条 vs 第1201条这类**语义相邻、适用主体不同**的条文对

---

## 12. 运行与复现命令

```bash
# 环境（所有命令都必须带这两个变量，否则中文 stdout 按 GBK 解码会出假红）
export PYTHONIOENCODING=utf-8 PYTHONUTF8=1
PY="D:/ProgramData/anaconda3/envs/civil-qa/python.exe"

# 四道门禁（2026-11-15 收尾实测通过）
"$PY" -m py_compile app/judge.py app/eval.py app/loop/discipline.py app/loop/protocol.py \
    app/loop/refbudget.py app/verify/verdict.py scripts/run_eval.py \
    tests/test_judge_semantics.py tests/test_loop_discipline.py tests/test_prompt_v10.py \
    tests/test_prompt_v10_coupling.py tests/test_refs_semantics.py   # EXIT 0
"$PY" -m ruff check app/ scripts/ tests/                    # All checks passed!
"$PY" -m pytest -o addopts="" -q \
    tests/test_judge_semantics.py tests/test_loop_discipline.py tests/test_prompt_v10.py \
    tests/test_prompt_v10_coupling.py tests/test_refs_semantics.py  # 91 passed
export -n CIVIL_QA_GEN_DISCIPLINE CIVIL_QA_PROMPT CIVIL_QA_JSON_MODE CIVIL_QA_FC 2>/dev/null \
  || unset CIVIL_QA_GEN_DISCIPLINE CIVIL_QA_PROMPT CIVIL_QA_JSON_MODE CIVIL_QA_FC
"$PY" -m pytest -o addopts="" -q                            # 2191 passed / EXIT 0

# 复核评测口径（只读 json，不调模型）
"$PY" reports/_tmp/audit_status_ok_crosstab.py
"$PY" reports/_tmp/audit_breakdown.py
"$PY" reports/_tmp/audit_crosscheck.py

# 提交（reports/ 在 .gitignore，必须 -f；不 push）
git add -A && git add -f reports/ && git commit -m "..."
```

**实测门禁结果（本轮 Lead 亲自执行）**

**实测门禁结果（2026-11-15 收尾，Lead 亲自执行；稳定态，无并发写入）**

| 门禁 | 结果 |
|---|---|
| `py_compile`（本轮 13 个改动文件，含 `app/loop/engine.py`、`tests/test_loop_repeat_guard.py`） | **EXIT 0** |
| `ruff check app/ scripts/ tests/` | **All checks passed! EXIT 0** |
| 定向 pytest（judge 语义 + 覆盖判定 + 引用语义 + v10 耦合） | **91 passed** |
| 定向 pytest（R-11：engine + repeat_guard + discipline + repair + refusal + verify） | **80 passed** |
| 全量 pytest（`-o addopts=""`） | **2144 passed / 0 failed / EXIT 0**（90.27s，见下方口径变更与后续增量） |

> **计数说明（含口径变更，必读）**：
> ① 本轮基线 **2122 passed**；R-11 修复后独立门禁为 **2196 passed**，+74 全为新增守卫——`test_judge_semantics.py` 13、`test_loop_discipline.py` +3、`test_refs_semantics.py` 10、`test_prompt_v10_coupling.py` 43、`test_loop_repeat_guard.py` 4、`test_engine.py::test_zero_citation_repeat_is_rescued_before_give_up` 1。
> ② 随后测试文件被**有意合并**（已向用户确认，非事故）：7 个 prompt 测试合并为 `tests/test_prompt_contract.py`，并合并 `test_stratified_sampling` / `test_eval_gate` / `test_compare_modes` / `test_trace_stats`，用例数 **2196 → 2089（−107）**。差额已逐项对平：prompt 61→36（−25）、stratified 60→36（−24）、eval_gate 21→10（−11）、trace_stats 5→3（−2）、compare_modes 5→3（−2）、`test_prompt_v10_coupling.py` 43→0（−43），合计 −107，**无未知缺口**（HEAD 副本用 `git show HEAD:` 重建在 `reports/_tmp/recon/`，`testpaths=["tests"]` 保证不被正常收集）。
> ③ 覆盖率对账发现 3 条**真缺口**并已补断言（只补断言，不恢复 7 文件分裂结构）：v5「不增加引用数量」自我约束（`test_v5_clause_does_not_raise_citation_limit`）、全版本渲染幂等（`test_render_is_idempotent`，10 个版本）、`compare_modes` 与 `run_eval` **跑同一批题**的行为契约 + `--limit` 旧语义（`test_compare_modes_stratified_shares_sampling` / `test_compare_modes_limit_keeps_old_semantics`）。
> ④ 补回后基线为 **2102 passed / 0 failed**（85.58s）= 2089 + 11（契约新增）+ 2（compare_modes）。此后每层修复各带新守卫，基线依次为 **2110**（反向指令裁决 5）→ **2118**（继承 7 + `judge.failure_kind` 口径 1）→ **2123**（适用性冲突降级 5）→ **2128**（引用计数去重 5）→ **2134**（`故` 词边界 + 继承双向 6）→ **2140**（`no_citation` 补救提示清单化 6）→ **2143**（按 attempt 升级指令 3）→ **2144**（升级诊断按上一轮字数分型 1）。
> ⑤ **本报告此后一律以 2144 为门禁基线**。任何臂间比较之前必须先确认：门禁在该基线上为绿、且 shell 内无 `CIVIL_QA_*` 残留 —— 本轮已三次遇到「持久 shell 残留 env → 全量假红」，不能靠记忆断言环境干净。
>
> **三条假红的留痕（全部非回归，稳定态重跑即绿）**：
> ① 并行落码期间曾出现 2190 passed / 1 failed（`test_pipeline_and_loop_are_interchangeable`），根因是持久 shell 里残留 `CIVIL_QA_GEN_DISCIPLINE=1`（引擎侧纪律被打开的正常产物）；
> ② 另一线改写 `protocol.py` 期间 `test_prompt_v10_coupling.py` 在**收集阶段**导入失败（`resolve_render_version` 尚未出现）；
> ③ R-11 首次全量出现 `8 failed / 2188 passed`，8 红**全部**落在 `tests/test_eval_gate.py`（用例以 `subprocess` 起 `scripts/eval_gate.py` 再断言中文子串）。实测控制台代码页为 **936(GBK)**，强制 `PYTHONUTF8=1 PYTHONIOENCODING=utf-8` 单独重跑该文件 → **21 passed**，且 `scripts/eval_gate.py` 不在 `git diff --stat` 内。**所有跑批与门禁都应带这两个 UTF-8 变量。**
> ④ **（源头已修）** 上一条的「代码页 936 假红」已在**测试源头**修掉：现行 `tests/test_eval_gate.py` 在 `subprocess` 里显式注入 `PYTHONIOENCODING=utf-8` / `PYTHONUTF8=1`，并加 `encoding="utf-8", errors="replace"`。因此「所有命令必须手动带 UTF-8 变量」降级为**建议**——测试自身已不再依赖控制台代码页。
> 报告按稳定态数据记。

---

## 13. 后续优化建议（按证据强度排序）

按证据强度排序（2026-11-15 实测后重排，前两条是下一轮唯一值得先做的事）：

1. ~~先修 R-11~~ **R-11 已于 2026-11-16 修复**（成因：`no_citation` 被误列「不可修」，提前收口抢在 `no_citation_rescue` 之前 return；修法为单点判据 `repeat_is_unrecoverable()` + 双向守卫）。**A8 已实测**：`repeated_answer` **5→1**、定向 5/5 上翻（T04/T06/T08/T49/T64 由 113 字符引擎模板变为 316–433 字符实质作答，T64 由 12 轮 / 45,869 token 降到 5 轮 / 14,348 token），但配对 **5 上 4 下**、净 +1 落在 ±1 题噪声带内 → **不判为「已改善」**；下翻 T02/T09/T16 变 `retry_exhausted`、T46 变第二种 `repeated_answer`（收口那轮打回已无具体原因）。原始分析保留如下：这不是提示词问题也不是检索问题——模型交出与上一轮**逐字相同**的答案后，`app/loop/engine.py` 的 `repeated_answers >= 1` 且「无具体原因」即判 `give_up`。可行的最小改造方向（未实施、未验证）：①区分「逐字相同且缺陷已定位」与「逐字相同且缺陷未定位」——前者应换修复动作（如 `trim_refs` / `fix_citation_map`），不该直接收口；②对 `repeated_answer` 也记录 `repair_plan`，让它在轨迹里可归因。**在这一条修好之前，任何"四开关/v10 有收益"的结论都不可信**，因为它们的效果会被这个收口吞掉。
2. **补测量精度（R-12）**：至少对每条臂重复 3 次，或用配对检验；同时把 `gold_cover_rate` 从「单臂比较指标」降级为「大批量才看」的指标——本轮实测它在两次**同配置**基线之间就跳 0.1667。判据须在跑前写死并含分母与作废条件。
3. **补 R-07 的度量**：给 `citation` 加「应适用条文」维度，否则 T46 类错误永远被算作部分命中。当前 `applicability_correctness` 恒为 `unknown`，意味着论文里**无法报告法条适用性正确率**，只能报告「是否引到 gold」。
4. **`refusal_accuracy` 强制毗邻打印 `n_refusal_needs_review`**（本轮已实现，作为口径纪律保留）：这是 P1 那道论文级错误的根因。
5. **给新增的 `repeated_answer` / `structure:*` 类 check 补 `metric_formulas` 说明**（本轮 `judge.py` 已建该字段，新 check 需登记），避免再出现「把信息项当门控量」的口径错误（`refs:N` 就是这么被误读了一整轮）。
6. 宪法性提醒（本轮实测再次验证）：**不要把 `completion_rate` 当准确率**；**不要把「缺陷已修」写成「指标改善」**——本轮三处缺陷确实修好了，但九臂里没观察到超过基线的收益，两件事必须分开写。

---

## 14. 结论：完成了什么、没完成什么

### 14.1 已完成（有代码、轨迹或门禁支撑）

- **P0-1 从「只落文档」变成「落到代码」**：`app/judge.py` +341/−3 新增 12 个逐题派生字段与逐指标分母（`execution_status` / `answer_status` / `correctness` / `refusal_correctness` / `citation_correctness` / `applicability_correctness`（恒 `unknown`）/ `question_coverage` / `failure_types` / `review_required` 等），**R-02 已修**（`by_category.ok_rate` 剔除 `ok is None`，旧口径保留为 `ok_rate_incl_review` 并输出 `n_excluded`）；配 13 例守卫与只读复算通道 `reports/_tmp/rederive_p01.py`。
- **八处实现缺陷已修 + 一处口径更正，均有代码/轨迹级证据**（前 4 处见下，第 5–9 处见本节末）：
  1. **v10 与 `CIVIL_QA_GEN_DISCIPLINE` 解耦**（`protocol.py` +44/−1）：纪律关时 `build_system_prompt('v10') == build_system_prompt('v4')` 整串相等（3509/`ee8f1834`），纪律开才 4179/`8eae43e2` 且含条款；v1–v9 两态指纹全等。
  2. **`structure:missing_question_points` 近乎恒真**（`discipline.py` +39）：阻断条件收紧为只认 `decisive` 要点缺失 + 系统模板答复早退；该 check 从 A1 的 18/28、A3 的 7/12、A5 的 8/12 降到 **A6/A7 的 0**。
  3. **P1-1 口径更正**：`refs:N` 是信息项（`verdict.py:176`），门控是 `too_many_refs:N`（`:222`）；全库 `too_many_refs` 触发 **0 次**，旧文档「打回 32 次、收敛在 7 条」无原始证据。`refbudget.py`/`verdict.py` 仅注释与 docstring 变化（**AST 全等**证明），新增 `tests/test_refs_semantics.py` 10 例。
  4. **R-11 `repeated_answer` 收口**（`engine.py` +51/−3，2026-11-16）：`no_citation` 从「不可修」摘出，判据落成单点 `REPEAT_UNRECOVERABLE_CHECKS = {"empty_answer","no_answer_claim"}` 与纯函数 `repeat_is_unrecoverable()`；`refs:N` 仍按信息项忽略，重试上限仍由 `verify_max_retries` 兜底，`refusal.py` 依赖 `checks` 含 `repeated_answer` 的归类语义未变（只收窄触发条件，未删出口）。守卫双向：`tests/test_loop_repeat_guard.py` 4 例 + `tests/test_engine.py::test_zero_citation_repeat_is_rescued_before_give_up`（断言必须出现 `no_citation_rescue` 且 `checks` 不得含 `repeated_answer`）。A8 实测（与 A7 逐位同配置）`repeated_answer` 5→1、定向 5/5 上翻、配对 5 上 4 下、净 +1 落在 ±1 题噪声带内 → **不判为「已改善」**；全量门禁最终为 **2144 passed / 0 failed**（口径变更见 §12）。
  5. **「沉默打回」**（`verdict.py` + `repair.py`）：`chain_repair` 分支原只写 `res.chain`、从不登记进 `res.checks`，而引擎 `repeat_is_unrecoverable()` 只读 `checks`，`refs:N` 又是一律忽略的信息项 → 集合为空 → 判「无任何可执行修复方向」→ `repeated_answer` 收口，把链上已算好的定向反馈整段丢掉。修法：`res.checks.extend(report.checks)` + `CHECK_TO_DEFECT["chain"] → DEFECT_CITATION_MISMATCH`（动作 `fix_citation_map`，不需新证据）。复测 `repeated_answer` **2→0**、`chain:repair` 稳定出现、每轮都有 `repair_plan`；守卫 `tests/test_chain_diagnosis_checks.py` 3 例。
  6. **反向指令交替裁决**（`repair.py::_arbitrate()`，上限 1 次）：`too_many_refs`（上限 6，要求删）与 `chain:repair`（核心结论无支撑，要求补）方向相反时，发一次**合并指令**（把一条引用从非核心论断挪进结论句，既非新增也非只删）。读 `plan` 全字段证实它只在真交替时触发（A9 rerun2 `feedback_chars=293`），A12 判读确认它不是主因。守卫 `tests/test_repair_arbitration.py` 5 例。
  7. **适用性冲突降为诊断**（`chain.py::run_chain` 的 `reasons` 拆 hard/soft）：适用性 `NOT_APPLICABLE` 的输入是「检索到的条文 × 题面事实」的确定性比对，模型既改不了条文集合也推翻不了判定，唯一「修法」是删引用（会撞 `no_citation` 或让核心结论失支撑）。A10 实测 `chain:app:不适用` 从阻断路径消失；真错引 / 原文不一致 / 核心无支撑 / 删引用掩盖仍 `repair`。守卫 `tests/test_chain_applicability_soft.py` 5 例。
  8. **引用计数按不同法条去重**（`verdict.py`）：`anchor.run_anchor()` 对 `extract_refs()` 的每条写法逐条 append **不去重**，而 `extract_refs()` 同时识别正文式「《民法典》第577条」与标签式 `<ref/>` → 同一法条写两次计 2 条，与提示词「最多引 6 条（不同法条）」不同源。A9/A10 的 `too_many_refs:7/:9`（含「稳定卡 9 条」）在 A11 的 16 次 verify 里**归零**。守卫 `tests/test_refs_dedup_gate.py` 5 例。
  9. **`故` 词边界 + 继承双向**（`chain.py`）：`故` 被子串匹配时把「故意 / 事故 / 无故」全判成 `conclusion`（尾部 4000 行轨迹里 108 / 34 / 33 次），而 `core_claim()` 取第一条 conclusion → 核心句被一句「事故…」劫持；且继承只认「紧邻上一条」，而 T46 的 12 轮真实答案核心句**全部在 `idx=0`（`prev=null`）**、`next` 是 `["claim","supported",1]`，结构上永不命中。修法：`is_conclusion_sentence()`（`故` 仅句首才算）+ `_support()` 两步（先基线判定，再对无自带引用的结论句看紧邻前/后各一条；不级联、不伪造 `citations`）。守卫 `tests/test_claims_conclusion.py` 6 例。**A12 实测 T46 2/3 passed（单题探针）、整臂 T46 passed（540 字符 / 2 轮 / 6,018 token）**；但整臂净差 0 题、且 4 道题下翻，故不记为「已改善」。
- **9 臂真实模型实测**（A0/A0b/A1–A7，同 12 题、串行、`reports/eval-opt-A*.json` 已落盘），并**首次量出噪声带**（±1 题；`gold_cover_rate` 抖 0.1667）。
- **门禁**：`py_compile` 13 文件 EXIT 0；`ruff check app/ scripts/ tests/` All checks passed；定向 91 passed + R-11 定向 80 passed + 契约/抽样定向 85 passed；全量 **2140 passed / 0 failed**（81.60s）。口径变更已在 §12 对平：R-11 后 2196 → 测试合并后 2089（−107 逐项可指认）→ 补回 13 条真缺口断言后 2102 → 逐层守卫 2110 / 2118 / 2123 / 2128 / 2134 → **2140**（`no_citation` 补救提示清单化 6 例）。

### 14.2 部分完成

- **v10**：耦合已解、格式层伤害已被 `JSON_MODE` 消除（A2 的 4 次 `gate:protocol_failure` → A4 的 **0** 次，且 A4 的 `gold_hit_rate` 0.6667 高于 A2 的 0.5000），但「v10 + 纪律」整体组合在 A7 未超基线（7/12）。**故 v10 仍应默认关（`PROMPT_VERSION` 仍 v4）**。
- **四开关（chain/discipline/refusal/refbudget）**：覆盖判定缺陷已修（A5 4/12 → A6 8/12），但 A6 与 A7 的 1 题差落在噪声带内**不可判**；且 A7 仍有 5 道 `repeated_answer`。**故四开关仍应默认关。**
- **P1-1**：代码层「不改」是经论证的决定（无缓解对象、开了也无效、且引入新盲区），不是遗漏；已交口径更正 + 10 例守卫。

### 14.3 尚未验证（不得写成已完成）

- **`repeated_answer` 收口（R-11）**：A7 的 5 道失败全部由它造成，**2026-11-16 已修**（`no_citation` 误列「不可修」，提前收口抢占 `no_citation_rescue`；修法为 `REPEAT_UNRECOVERABLE_CHECKS` + `repeat_is_unrecoverable()`），**但净效应尚未实测**（A8 待跑），故不写成「已改善」。
- **「按 attempt 升级补救指令」未获数据支持（A14/A14b）**：塌缩题数升级前 mean **1.50** → 升级后 mean **2.00**，`avg_tokens` mean **10,501 → 13,172（+25%）**，`n_passed` 11 / 9 落在 4 题抖动带内。故记为「已实现、未获数据支持」，与「补救提示列清单」（塌缩题数 mean 仍 1.5）并列写在 §8.1b；两层都保留但不宣称有效。
- **测量精度（R-12）**：同配置**八次**重复为 **8 / 11 / 12 / 11 / 11 / 10 / 11 / 9**（mean **10.38**，跨度 **4 题**，`prompt_fingerprint` 八次均为 `8eae43e2` / 4179 字符）。因此「±1 题噪声带」只属于六开关全关 + v4 的基线，**本轮所有基于 ±1 题的臂间判读全部作废**（含 A6 vs A7、A12 vs A8、A12 的 4 上 4 下配对）；A7 的负向结论降级为「方向可疑」，A12c 的 12/12 也不得写成「超过基线」。`gold_cover_rate` 的任何单臂差异同样不可用。须 ≥5 次重复或扩到 100 题才能下强结论。
- **法条适用性正确率（R-07）**：`applicability_correctness` 恒 `unknown`，**T46 类「引对条号但用错构成要件」在本批数据里完全不可见**。
- **100 题全量**：本轮只跑 28 题臂（A0/A1）与 12 题臂（A0b、A2–A7），**未跑 100 题全量**，跨法（cross）与多轮（multi）的结论受样本量限制。
- **113 条法律适用条件**：待人工核验，未当作已核验数据。

### 14.4 一句话总评

本轮交付的是**「把九处真实实现缺陷修掉 + 一处口径更正，并把『修好≠变好』用多臂 12 题实测和实测抖动带钉死」**，不是「指标提升」。最硬的三个数字：`gate:protocol_failure` 4→0、`structure:missing_question_points` 18→0、全部臂法律答案错误 0 题。

**最关键的一条否定结论（已按实测降级，必须照此引用）**：A7（全部修复叠加）7/12 < 基线 11/12，但**「超出噪声带」这一表述已作废** —— 同配置八次重复的 `n_passed` 为 **8 / 11 / 12 / 11 / 11 / 10 / 11 / 9**（mean 10.38，跨度 **4 题**，`prompt_fingerprint` 八次均为 `8eae43e2` / 4179 字符），故「四开关 + v10」这条臂的结论应写成**「方向可疑、需重复验证」**，不得再写成「已证实的负向结论」。

**唯一稳定可判读的代码级改善**：`repeated_answer` 频次 A7 **5** → A8 **1** → A12 起全部 **0**；T46 由 19 次单题实测全 `give_up`（5 轮 / 19.7–25.2k token / 84 字符引擎模板）变为本配置下多次重复全部 `passed`（2–3 轮 / 6–10.9k token / 540–708 字符实质作答）。不把这两条与「指标没变好」分开写，就等于拿「代码改了」冒充「系统变好了」。
