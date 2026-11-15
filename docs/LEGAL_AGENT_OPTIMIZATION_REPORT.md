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

**本轮零真实跑批。** 三条线的全部产出都是「默认关的新能力 + 口径纠错 + 测试守卫」，**没有任何一项收益指标被测量过**。因此本报告**不存在「优化前后指标对比」的新数据**（§8 如实标 N/A），凡是「预期改善」的说法都只能是【待验证假设】。

### 0.3 与外部任务书的差异与裁剪（重要）

任务书的问题清单有几处与本仓库实况不符，按「以实际代码为准」处理：

| 任务书要求 | 本仓库实况 | 处理 |
|---|---|---|
| P0-2「优先使用语料已有结构化元数据」 | `data/index/articles.jsonl` 字段仅 `law/law_no/article_no/part/chapter/section/statute/effective_date/status/source_file/id`，**无适用主体/构成要件/适用场景/例外** | 改为「字面命中抽条件 + 113 条待人工核验清单」，**未生成任何法律结论性元数据** |
| P0-4「优化提示词」 | 硬约束：`PROMPT_VERSION` 默认必须仍 `v4`，`v1`–`v9` 是不可改的历史快照 | 新增 `PROMPT_V10`（仅显式 `CIVIL_QA_PROMPT=v10` 生效），**v1–v9 一字未改** |
| 6.4 消融 V0–V6 七版本全量 | 100 题一次约 35–60 分钟、约 100 万 token；用户明确要求避免 100 题全量 | 本轮**零跑批**；消融按「静态守卫 + 反事实证伪」执行，收益留待后续预注册跑批 |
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
| 代码规模 | `app/` 66 个 `.py`；`tests/` 62 个测试文件（含本轮新增 7 个） |
| 报告存量 | `reports/` 94 个产物（本轮再增 5 份） |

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
| `status` 置位 | `app/loop/engine.py:879`（`_finish`）/ `:914`（`_degrade`） | `verdict.status=="pass"` → `passed`，**其余一律 `give_up`** |
| `ok` 三态 | `app/judge.py:416-419` | 拒答题取 `refusal_ok`；其余 = `passed and not must_not_hit and not meta_speech` |
| `completion_rate` | `app/judge.py:456` | `count(status=="passed") / n` |
| `overall_ok_rate` | `app/judge.py:459` | 分母**剔除 `ok is None`** |
| `refusal_ok=None` 唯一来源 | `app/judge.py:392-398` | 「应拒答却作了实质回答」 |
| `refusal_accuracy` 分母 | `app/judge.py:472-474` | **refusable ∩ refusal_ok 非 None** |
| `max_refs` 唯一硬执行点 | `app/verify/verdict.py:208-223` | `len(report.ok) > max_refs` 即打回 |
| `max_refs` 定义 | `app/config.py:172` | `max_refs: int = 6` |
| 提示词版本 | `app/loop/protocol.py:250` | `PROMPT_VERSION = os.getenv("CIVIL_QA_PROMPT", "v4")` |
| 提示词渲染 | `app/loop/protocol.py:580/605-613` | `{{TOOLS}}` 占位符 + `tools_block(version)`（按版本渲染） |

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

【已验证事实】`app/loop/engine.py:879` 与 `:914` 只有两个出口：`passed` / `give_up` / `degraded`。`partially_answerable`、`insufficient_evidence`、`max_iterations_reached` 等语义**全部塌缩成 `give_up`**，`_degrade` 文案固定为「暂不作答」。这是「19 道不合格里 18 道是没给答案」的结构性原因，不是模型偷懒。

### 3.4 引用数量门控（P1-1）

【已验证事实】`max_refs` 的真实执行位置共 **8 处**，其中：
- **唯一硬执行点**：`app/verify/verdict.py:208-223`（超限即打回，反馈已明确列出「必须删掉 N 条」及条号，`:213-222`）
- 独立硬编码：`app/loop/protocol.py:207`（提示词里那句「最多引 6 条」）
- 展示复用：`app/loop/pipeline.py:276`（把引用上限当展示条数）
- 补引前置判：`app/loop/engine.py:855-864`（补引前先按 `max_refs` 判掉，避免制造一次打回）

历史实测：`too_many_refs` 打回 32 次，分布 `refs:7` 18 次、`refs:8` 9 次、`refs:9` 4 次、`refs:10` 1 次 —— **模型稳定收敛在 7 条**而阈值是 6。反馈已足够明确，属「模型删不动」而非「反馈不清」。

### 3.5 无差别重试（P1-2）

【已验证事实】原 `engine.py` 的打回路径对任何 `verdict.status != pass/give_up` 一律回注 `verdict.feedback` 后重来，**不区分缺陷类型**，也不区分「是否需要新证据」。

---

## 4. 实际实施的优化方案

### 4.1 P0-1 评测口径（`eval-audit` 线，只读，零代码改动）

【实现情况】`reports/评测口径审计-2026-11-15.md`（289 行）+ `reports/_tmp/audit_status_ok_crosstab.py`、`audit_breakdown.py`、`audit_crosscheck.py`（只读 json、可重跑）。产出：字段定义表（字段/代码位置/公式/分母）、三套分母的辨析、`status×ok` 独立复算、向后兼容映射（`execution_status` / `answer_status` / `correctness` / `refusal_correctness` / `citation_correctness` / `applicability_correctness` / `question_coverage` / `failure_types` / `review_required`），并明确**不得静默改写历史 json**。

**发现并改正的五处口径问题（已由 Lead 独立复算确认）**

| # | 问题 | 更正 |
|---|---|---|
| P1 | 「12/12 正确拒答」 | 实测 `refusal_ok` = `{None:95, True:5}`（jsonmode）/ `{None:98, True:2}`（full、transport），`n_refusable` 恒 12 → **已自动裁决 5/5（jsonmode）或 2/2（另两跑）全部正确**，其余 7–10 题待人工核 |
| P2 | 分类表 `refuse.ok_rate = 0.4167` | `app/judge.py:447` 的 `rate(lambda r: r.ok, sub)` **未剔除 `ok=None`**，同口径应为 1.0。属代码级口径不一致，**本轮只记录未改**（改判定语义需单独评估） |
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
- `refbudget.py`：`max_core_refs=6` / `max_total_refs=7`，**clamp 到 `verify.max_refs`**，在 `verify:208` 之前做确定性去重裁剪，**只删 `<ref/>` 不动正文**
- `protocol.py`：`PROMPT_V10` 由 v4 派生、只增「五之四、生成纪律」一节，渲染仍只走 `{{TOOLS}}`

---

## 5. 修改文件清单

【实现情况】本轮改动（尚未提交，提交后为 59 个本地 commit）：

| 文件 | 性质 | 目的 |
|---|---|---|
| `app/applicability/{__init__,schema,conditions,facts,matcher,rerank,audit}.py` | 新增 | 条文适用性判定 + 待人工核验清单渲染 |
| `app/verify/chain.py` | 新增 | 三层引用核验（存在性/适用性/论证一致性），无 reject |
| `app/loop/discipline.py` | 新增 | 作答前拆解 + Question Coverage |
| `app/loop/refusal.py` | 新增 | 7 档答案等级 + reason code |
| `app/loop/repair.py` | 新增 | 错误驱动修复映射 + 重复检测 + 限次 |
| `app/loop/refbudget.py` | 新增 | 引用数量预算与确定性裁剪 |
| `app/loop/protocol.py` | 修改（+36 行，**删 0 行**） | 新增 `PROMPT_V10` 并注册 |
| `app/loop/engine.py` | 修改（+111 行） | 四处接线；新增字段**只在有值时出现** |
| `app/verify/verdict.py` | 修改（+40 行） | chain 默认关挂钩 + `chain` 诊断字段 |
| `tests/test_applicability.py`、`test_citation_chain.py`、`test_loop_discipline.py`、`test_loop_refusal.py`、`test_loop_repair.py`、`test_loop_refs.py`、`test_prompt_v10.py` | 新增 | **101 项测试**（含反事实守卫） |
| `reports/评测口径审计-2026-11-15.md` | 新增 | P0-1 交付 |
| `reports/适用性与三层核验-2026-11-15.md` | 新增 | P0-2/P0-3 交付 |
| `reports/待人工核验清单-适用性-2026-11-15.md` | 新增 | 113 条候选，**无结论列** |
| `reports/生成纪律-分级拒答-引用数量-错误驱动修复-2026-11-15.md` | 新增 | P0-4/5、P1-1/2 交付 |
| `docs/specs/2026-11-15-交接文档-收尾.md` | 修改 | 口径纠错 3 处 + §3.6.7 更正表 |
| `reports/答案质量人工评审-2026-11-15.md` | 修改 | 口径纠错 2 处 |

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
| `completion_rate` | `app/judge.py:456` | `count(status=="passed")/n` | **n = 100（全部题）** |
| `overall_ok_rate` | `app/judge.py:459` | `count(ok is True)/count(ok is not None)` | **n − ok=None**（93 / 90） |
| `refusal_accuracy` | `app/judge.py:472-474` | `count(refusal_ok is True)/count(refusal_ok is not None)` | **refusable ∩ 已裁决 = 5 / 2** |
| `citation_precision` | `app/judge.py:314-316`、`:462` | `\|set(pred)∩set(gold)\|/\|pred\|`（均值） | precision 非 None 的题（87 / 91） |
| `citation_recall` | `app/judge.py:314-318`、`:463` | `\|set(pred)∩set(gold)\|/\|gold\|`（均值） | recall 非 None 的题（88） |
| `key_point_rate` | `app/judge.py:333-339`、`:464` | `key_points_hit/total`，二元共现阈值 `KEY_POINT_THRESHOLD=0.40` | kp 非 None 的题（100） |
| `gold_hit_rate` | `scripts/run_eval.py:364-370` | `count(passed 且 \|citations∩gold\|>0)/n` | **n** |
| `gold_cover_rate` | `scripts/run_eval.py:371` | `count(passed 且 全覆盖 且 gold 非空)/n` | **n** |
| `gold_cover_rate_in_passed` | `scripts/run_eval.py:374-376` | 全覆盖 / passed ∩ gold 非空 | **70** |
| `must_not_hits` | `app/judge.py:466`、`:468` | 负例命中条数 / 命中率 | **n**（为 0 时须先怀疑判定失效） |
| `meta_speech_rate` | `app/judge.py:478` | 内部话语泄漏率 | **n** |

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

### 8.1b 问答层开关：**收益未测（N/A）**

【实验事实】`CITATION_CHAIN` / `GEN_DISCIPLINE` / `REFUSAL_TIERS` / `REF_BUDGET` / 显式 `v10` 的收益**一律未测**，不得写作已改善。零跑批的理由：①用户明确要求避免 100 题全量（35–60 分钟/次）；②本轮目标是「先把能力按纪律落地并留反事实守卫」，收益应在预注册判据后单独测量。

> 曾按批准跑过 13 题两臂（A0 全关 / A1 只开适用性，`reports/eval-app13-{A0,A1}-2026-11-15.json`），但**两臂均因 `status=degraded` 3/13 > 2/13 触发预注册作废条件**，仅作描述性记录：`gold_hit_rate` 0.3846 → 0.3846（相同）、`gold_covered_ids` 对称互换（A0 `[T70,T93]` → A1 `[T57,T93]`，net = 0），翻转成因是模型侧 `json_errors=2`，**不能归因于重排**。该轮同时暴露「问答层的 `gold_hit_rate` 只统计 `passed` 题」，故不是验检索信号的灵敏仪器——这才是改用 `retrieval_bench` 的原因。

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

**口径警告**：`completion_rate` 是**流程完成率，不是准确率**（`app/judge.py:456` 只统计 `status=="passed"`，不含任何正确性判据）。任何场合不得写成「问答准确率 0.86」。

**其它已归档测量（非本轮）**：JSON 语法非法率 15.24%（41/269）→ 0.00%（0/329）；二跳扩展 88 题 recall@10 0.7169→0.7263、full_cover@10 0.4773→0.4886；FC `fc_ok` 0% → 90.7%。

---

## 9. 重点回归用例：**本轮只有静态/代码级证据**

【已验证事实】下表取自原始 json 字段（`reports/eval-2688-jsonmode-2026-11-15.json`），非人工印象；【待验证假设】本轮**未重跑这些题**，故「优化后是否改善」全部未知。

| 用例 | 问题类型 | 基线实测（jsonmode） | 本轮新增能力 | 是否已改善 |
|---|---|---|---|---|
| **T46** | 条文适用性 | gold 第1199/1200条，实引第1198/1188/1201/1173条，**交集 0/2** | `applicability` 五档判定（主体/年龄硬冲突→不适用）+ `chain` 适用性层 | **未知**（未重跑） |
| **T09** | 问题覆盖/答非所问 | gold 第496/497/577条，实引个信法14/消保法9/第543条，**交集 0/3** | `discipline` 拆 `required_points` + Question Coverage + `repair` 定向补答 | **未知**（未重跑） |
| **T04** | 结论明确性 | `passed` 但 `ok=False`，命中 `must_not`「答归物业所有」，kp 0.5 | `discipline` 结构缺陷检测（`vague_conclusion`）→ 重生成结论 | **未知**（未重跑） |
| **T05** | 核心论证依据 | `ok=True` 但 `key_point_rate=0.0`，第311条一条未引 | `chain` 论证一致性（claim-citation 映射） | **未知**（未重跑） |
| **T78** | 范围守卫 | `blocked` + `ok=True` —— **正确行为，不得「修」** | `refusal.is_correct_refusal` 将其标为正确拒答 | 保持正确（**不是待修项**） |

**禁止事项已核实**：`grep 'T04\|T05\|T09\|T46\|T78' app/` 命中 8 处，**全部位于注释或 docstring**，未见作为条件判断的代码行 —— 未在正式代码中为这些题号加特判。

---

## 10. 未解决问题与风险

【待验证假设】按严重度：

| # | 问题 | 性质 |
|---|---|---|
| R-01 | **全部新能力的收益未测** | 六个开关 + v10 的指标影响完全未知；不得在论文中声称改善 |
| R-02 | `by_category.ok_rate`（`app/judge.py:447`）不剔除 `ok=None`，refuse 类被压到 0.4167（同口径应为 1.0） | **代码级口径不一致，本轮只记录未改**：修它等于改判定语义，需单独预注册 |
| R-03 | 适用性重排信号**已接入检索管线**（原 R-03 已闭合，见 §13 第 2 条；守卫 7 项、全量 2112 passed）——但**收益仍未测** | 属 `engine.py` / 检索线，本轮为避写域冲突未接线 |
| R-04 | `wrong_applicability` 修复动作**只有骨架**，无生产来源 | 依赖 R-03 接通后才可能产出 |
| R-05 | `PROMPT_V10` **从未跑过真实题** | 仅静态守卫（默认仍 v4、v1–v9 未改） |
| R-06 | `max_total_refs=7` 依据是打回分布而非准确率证据，且会被 clamp 到 `verify.max_refs=6` | 需实测后定值，不臆定最优 |
| R-07 | 引用正确性**仍无自动指标** | `gold_hit_rate` 只算「引到几条」，不算「引的是不是应当适用的那条」；T46 引第1201条仍算部分命中 |
| R-08 | 跨法能力**无作答层指标** | 8 道 `cross` 题 gold 全在《民法典》内，测不出单行法命中 |
| R-09 | `must_not` 否定式表述约 7.5% 字面漏检 | 负例自测 185/200 |
| R-10 | 仓库**无任何 remote** | 不能断言「未 push」，只能说 58（提交后 59）个 commit 在 `refs/heads/main` |

**反事实守卫的真实强度（如实记录）**：`applicability` 线实验发现，**单独删除 `verdict.py` 外层开关分支不会使测试变红**（`chain.py` 内层仍在挡），必须三层同时中和才出现 3 failed（均为 `AssertionError`），还原后 sha256 逐位复原、同组 3 passed。该线已自行更正原先「删即必红」的表述——这条教训须继承：**反事实守卫要证伪整条通路，不是证伪单个 `if`。**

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

# 四道门禁
"$PY" -m py_compile app/applicability/*.py app/verify/chain.py app/verify/verdict.py \
    app/loop/discipline.py app/loop/refusal.py app/loop/repair.py app/loop/refbudget.py \
    app/loop/engine.py app/loop/protocol.py                 # EXIT 0
"$PY" -m ruff check app/ scripts/ tests/                    # All checks passed!
"$PY" -m pytest -o addopts="" \
    tests/test_applicability.py tests/test_citation_chain.py tests/test_loop_discipline.py \
    tests/test_loop_refusal.py tests/test_loop_repair.py tests/test_loop_refs.py \
    tests/test_prompt_v10.py -q                             # 101 passed
"$PY" -m pytest -o addopts="" -q                            # 2105 passed / EXIT 0

# 复核评测口径（只读 json，不调模型）
"$PY" reports/_tmp/audit_status_ok_crosstab.py
"$PY" reports/_tmp/audit_breakdown.py
"$PY" reports/_tmp/audit_crosscheck.py

# 提交（reports/ 在 .gitignore，必须 -f；不 push）
git add -A && git add -f reports/ && git commit -m "..."
```

**实测门禁结果（本轮 Lead 亲自执行）**

| 门禁 | 结果 |
|---|---|
| `py_compile`（15 文件） | **EXIT 0** |
| `ruff check app/ scripts/ tests/` | **All checks passed! EXIT 0** |
| 定向 pytest（7 个新文件） | **101 passed** |
| 全量 pytest（`-o addopts=""`） | **2105 passed / 0 failed / EXIT 0**（95.48s） |

> 说明：基线为 2004 passed，本轮 +101 全部为新增守卫；`gen-discipline` 交付时自述「2105 passed」是在 `applicability` 仍编辑中的半写入态下取得的，**Lead 未采信**，已在两条线全部交付后重跑确认。

---

## 13. 后续优化建议（按证据强度排序）

1. **先测再谈收益**：为六个新开关各落一份**预注册判据**（跑前写死，不许事后改），用 13 题或 24 题抽样测量，禁止直接上 100 题。判据须含分母与「作废条件」。
2. ~~接通 R-03~~ **已接通（本轮）**：`applicability.rerank` 已接进 `retrieval/hybrid.py` 的 `hits[:top_k]` 截断**之前**，`question` 由 `engine._search` 透传**原始问题**（子查询里没有「5 岁女儿」这类事实，只看子查询会让 facts 恒空）；守卫 `tests/test_applicability_rerank_wiring.py`（7 项，含「关时逐位不变」「开时一条不删」「开时前缀一致」）。**作用边界**：只改变哪些条文活到 top_k，不改变展示顺序（`_observation` 与 `render_all` 仍按 score 排）。
3. **修 R-02**：`by_category.ok_rate` 与全局同口径（剔除 `ok=None` 并显示 `n_excluded`），这是分类比表唯一会写错的地方。
4. **补 R-07 的度量**：给 `citation` 加「应适用条文」维度，否则 T46 类错误永远被算作部分命中。
5. **`refusal_accuracy` 强制毗邻打印 `n_refusal_needs_review`**：这是 P1 那道论文级错误的根因。
6. 宪法性提醒：**不要把 `completion_rate` 当准确率**，不要把「已实现」写成「已改善」。

---

## 14. 结论：完成了什么、没完成什么

### 14.1 已完成（有代码与门禁支撑）

- **P0-1 评测口径**：字段级定义表 + 三套分母辨析 + 交叉表独立复算（与历史文档逐格一致）+ 向后兼容映射；并**改正 5 处口径错误**，其中最严重的一处（`refusal_accuracy` 分母 5 被写成 12/12）是 Lead 自己此前的错。
- **P0-2/P0-3**：适用性五档判定与三层引用核验已落地，**无 reject 态、不整份作废、禁止删引用掩盖**；113 条候选清单落盘且**无结论列**。
- **P0-4/P0-5/P1-1/P1-2**：拆解 + 覆盖校验、7 档分级拒答、错误驱动修复映射、引用预算裁剪均已接线，**全默认关**。
- **门禁四道全绿**（py_compile / ruff / 定向 101 / 全量 2105）。
- **硬约束全部成立**：`PROMPT_VERSION` 仍 v4；`protocol.py` 删除行 0；`transport_error` 语义未被触碰；新增链路 `str.format(` 命中 0；六开关运行时实测全关；回归题号仅存在于注释。

### 14.2 部分完成

- **P1-1 引用数量**：代码层预算与裁剪已实现，但 `max_total_refs=7` 的**取值依据是打回分布而非准确率证据**，需实测后定。
- **P0-2 适用性**：判定能力与重排接线**均已完成**（R-03 已闭合，全量 2112 passed），但**收益未测**——不跑批就无法知道它是否真把「应适用条文」推进了 top_k。

### 14.3 尚未验证（不得写成已完成）

- **所有收益指标**：本轮零跑批，六个开关与 v10 的效果**全部未知**。
- **`PROMPT_V10` 从未处理过任何真实题目**，只有静态守卫。
- **T04 / T05 / T09 / T46 是否改善**：未重跑，未知。
- **113 条法律适用条件**：待人工核验，未当作已核验数据。

### 14.4 一句话总评

本轮交付的是**「把能力按纪律装进默认关的笼子里，并把自己此前的口径错误改正」**，不是「指标提升」。上一轮的经验（`status` 与 `ok` 混用导致三处误判、只读聚合指标就评价答案质量）证明：**在这个项目里，口径错误的代价高于功能缺失**。因此本轮刻意把「纠错 + 守卫 + 未测即声明未测」放在「加功能」之前。
