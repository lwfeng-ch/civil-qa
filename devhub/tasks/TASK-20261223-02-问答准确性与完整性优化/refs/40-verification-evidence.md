# TASK-20261223-02 验证证据

## E5 执行结果

验证方，2026-12-23。复核测试和预注册实验时读本节。按主单 E2、D4 #2 和预注册执行。命令从项目根运行，`PYTHONUTF8=1`、`PYTHONIOENCODING=utf-8`，下表 `py` 指 `.venv/Scripts/python.exe`。离线及预览日志位于 `tests/_tmp/qa-check-1798020710/`。

| 验证项 | 实际结果 | 证据 |
|---|---|---|
| 静态复审 | 首轮及先前复审均在静态阶段打回。本次只核对 #7–9 和直接回归。新增更正、追问和翻倍判断分别处理，沿用原退回路径，未新增动作或外调 | `exec-trace-list.md` 二 #7–9 |
| #7–9 定向 | `19 passed, 94 deselected, 1 warning in 1.16s` | `denial.log`，`tests/test_amount.py:212–241` |
| E2 #1 | `236 passed, 1 warning in 8.18s`，警告来自 FastAPI 引用的弃用模块 | `e2-1.log` |
| 全量收集 | 原命令 `py -m pytest -o addopts='' -q --tb=line` 在收集阶段退出 2，4 份临时工作副本的 `tests.conftest` 同名冲突，尚未执行测试 | `full.log:3–10,22–23`，`status.log` |
| 全量范围 | `git check-ignore -v tests/_tmp/` 命中 `.gitignore:50`，该目录受版本控制文件 0 个。仅对以上命令追加 `--ignore=tests/_tmp`，项目用例执行一次 | `pyproject.toml:23–27` |
| Ruff | `All checks passed!`，退出 0 | `ruff.log`，`py -m ruff check . --extend-exclude .superpowers --cache-dir tests/_tmp/qa-check-1798020710/ruff-cache` |
| 全量执行 | `3159 passed, 1 warning in 179.40s`，退出 0，只有同一弃用警告 | `full-project.log:51`、`status.log` |
| 覆盖率 | 用 `py -m coverage run` 重测 E2 #1，236 项通过。`py -m coverage report` 六模块合计 1498 条语句、320 条未覆盖，79%。开关 100%、金额 94%、流水线 85%、脚本 78%、核验 76%、提示 71%。未设定本单阈值 | `cov-test.log:11`、`coverage.log:3–10` |
| E2 #2 预览 | A2 为 off、guard、amount，A1 反序，A3 同 A2。共 9 项。两项凭据存在，预注册模型、脱敏、安全及数字锚定检查均为 True | `preview.log`、`environment.log` |
| E2 #2 真实 A | `py -I scripts/run_answer_quality.py --phase A --run` 仅执行一次，进程退出 0。9 项均完成，9 项 `retrieval_drift=true`，可验证配对 0/3，真实改善未验证 | `a-run.log`，下表及隔离目录 |
| 后续 | B、C、final 按本次委托停止于 A。开发集未达标，E2 #3 未执行，未启封。保留当前记录，不选择性补跑 | 主单 C1、E2，`docs/preregister/qa-answer-quality.md:22–30` |

### A 组真实记录

隔离目录 `tests/_tmp/qa-quality-cospqf6a/`。`manifest.jsonl` 确认模型 `nvidia/nemotron-3-ultra-550b-a55b`、温度 0、9 项排程无重复。`off`、`guard` 共用同一提示指纹，`amount` 为另一指纹，各版本内一致。

- 首批锁定指纹 `9cdaa0585a90c34d952ef80968ca569c2e6a000edcc83d2371d13ec60aeabca6`
- 源快照 `fe31b1675f094e6923ec5aa98843c801d2a944623b8670dbef04fb08bbe6c2e6`

逐条核对 `pairs.jsonl` 与相应子目录 `requests.jsonl`、`turns.jsonl` 一致。`summary.jsonl` 各臂均为 3 道应答题，`must_not_kind=text`，`errors=0`，`failed=[]`、`not_run=[]`，`unverified=[A2,A1,A3]`。全部 63 次请求中生成 42 次 HTTP 200，向量 10 次 HTTP 400 和 1 次 ReadTimeout，重排 9 次 HTTP 400 和 1 次 ReadTimeout，发送前拦截 0。37 个检索健康记录中 36 个向量及重排均不可用，1 个仅重排不可用。逐条 `transport_error=false`，以实际请求事件与检索降级为准。元数据没有 400 的服务端原因，不能据此确定根因。

| 版本 | 检查记录 | 请求 | token | 逐题耗时合计（秒） |
|---|---|---:|---:|---:|
| off | 2 passed，1 give_up | 20 | 47835 | 380.859 |
| guard | 3 give_up | 22 | 82112 | 251.437 |
| amount | 3 give_up | 21 | 72501 | 207.900 |
| 合计 | 2 passed，7 give_up，均未验证 | 63 | 202448 | 840.196 |

按题隐藏版本，用种子 20261223 与目录名计算 SHA-256 前五位作为盲号并排序，审阅后核对版本。下表为观察记录。全部 `give_up` 均为 `retry_exhausted`，最终仅有未作答说明，引用为空，记关键遗漏，未见可供核验的金额断言。无正确拒答、错误拒答或独立降级出口。检索降级影响全部版本，不能据此归因或计算净改善。

| 题目 | off | guard | amount | 内容核对与证据 |
|---|---|---|---|---|
| A1 | 8b9f3 passed | 97c24 give_up | 7ff0c give_up | off 引第 586、587 条可支持上限和双倍规则，漏 28,600 元基数、1,400 元差额及其退还假设、58,600 元算式和 6 万元请求判断。`pairs.jsonl:4–6` |
| A2 | 0fdb3 passed | e7c07 give_up | 479c4 give_up | off 引第 586、587 条支持一般规则，未列 30,000 元恰到上限、无超额和 60,000 元算式。直接认定合同目的落空，题述转售事实不足以单独证明。`pairs.jsonl:1–3` |
| A3 | 6a019 give_up | 72885 give_up | 1ce9c give_up | 三版均未给 20% 上限、总价追问或适用条件，无引用。`pairs.jsonl:7–9` |

### 定金独立成稿增量复审

验证方，2026-12-23。上述离线全量、覆盖率及真实 A 组均早于本次修订。静态核对 `tests/_tmp/qa-local-compare/calc-diff.txt:49–76,86–106` 与 `tests/test_answer_quality_retry.py:119–196`。已检索且原稿有金额退回时，amount 及后续阶段才尝试成稿。两条必要依据须在池内且现行有效，正文规则需匹配。整稿重新进入 `_verify_once`，保留引用上限和核验失败出口。关闭态、guard、无引用及原阻断路径保留。

该轮因实现互审 #13 未进入验证（已打回）。该版仅有静态证据，未运行 E2 #1、Ruff、全量或真实调用。

### 最终修订离线复审

验证方，2026-12-23。`tests/_tmp/qa-reasoning-compare/increment.diff` 中的事实和多问指令早于最终文本。复核以当前源码为准，`app/answer_quality.py:36–71` 和 `app/verify/amount.py:120–123,139–145` 的相关段与 `tests/_tmp/qa-quality-iuxy88fd/app/` 对应段一致。本轮未外调、未启封。以下证据只验证离线行为。

- #13 已闭环。`tests/test_answer_quality_retry.py:199–215` 同一个测试覆盖五种前置另问及三种明确购买陈述。另问保留 `amount_unverified` 退回，三种陈述均可得到 54,000 元的复算结果。
- `tests/test_answer_quality.py:39–72` 对 facts 和 all 验证首答与重写、更正优先、依据不足时的限制，另测 all 下逐问区分主体、受损对象和例外。工具段、条号和补查上限有守卫。未新增外调入口、失败出口或重试额度。

项目根及解释器同上。以下日志目录为 `tests/_tmp/qa-final-1798023495/`。测试各有一条相同的 FastAPI 依赖弃用警告，无失败或跳过。

| 项目 | 本版结果 | 命令与日志 |
|---|---|---|
| E2 #1 | `247 passed, 1 warning in 9.13s` | 主单 E2 #1 八模块原命令，`e2-1.log` |
| Ruff | `All checks passed!` | `py -m ruff check . --extend-exclude .superpowers --extend-exclude tests/_tmp --cache-dir tests/_tmp/qa-final-1798023495/ruff-cache`，`ruff.log` |
| 项目全量一次 | `3170 passed, 1 warning in 179.17s` | `py -m pytest -o addopts='' -q --tb=line --ignore=tests/_tmp`，`full.log` |
| 六模块定向覆盖率 | 247 项通过。1573 条语句、313 条未覆盖，合计 80%。开关及指令 100%、金额 94%、流水线 85%、脚本 78%、核验 81%、提示 71% | 同上文六模块口径运行 `py -m coverage run` 和 `py -m coverage report`，`cov-test.log`、`coverage.log` |

### 事实与引用一致性增量

验证方，2026-12-23。上节全量及覆盖率均早于 `docs/preregister/qa-answer-quality-consistency.md` 所述新修订。静态核对 `tests/_tmp/qa-consistency-compare/verification.diff`、`app/answer_quality.py:77–145`、`app/verify/verdict.py:495–519` 及新增回放。仅 facts/all 下首次核验通过且有实际引用时核对现行正文，限定稿再走基础核验。关态和既有阻断出口保留。基础核验没有再次处理限定稿中的事实矛盾。

本次因实现互审 #15–18 未进入验证（已打回）。新快照的 E2 #1、Ruff、全量及覆盖率均未运行，无本版动态日志。未外调、未启封。

### 逐页签名与共同例外复核

实现审查方，2026-12-23。对照 `git status --porcelain`、`git diff --stat`、`git diff -- app/verify/verdict.py` 和 `tests/_tmp/qa-query-compare/last-change.diff:3–119`，按当前 `app/answer_quality.py` 复核。`app/verify/verdict.py:495–518` 保留现行引用筛选、限定稿复验和独立的 `consistency` 退回。未新增工具、外调或重试额度。原例静态通过，补充回放发现四项仍未闭环。未运行 E2 #2–3，未启封。

本节直接记录进程输出，环境和 `py` 同 E5 首段。离线开关按 `AGENTS.md:167`。三个 pytest 进程均仅见 FastAPI 引用 `opentelemetry._logs` 的弃用警告。以下四项退出码均为 0。

| 项目 | 运行方式 | 实际输出 |
|---|---|---|
| E2 #1 | 主单 `task-info.md:431` 八模块原命令 | `280 passed, 1 warning in 11.45s` |
| 全量一次 | `py -m pytest -o addopts='' -q --tb=line --ignore=tests/_tmp` | `3203 passed, 1 warning in 180.49s (0:03:00)` |
| Ruff | `py -m ruff check . --extend-exclude .superpowers --extend-exclude tests/_tmp --no-cache` | `All checks passed!` |
| 定向覆盖率 | `coverage.Coverage(data_file=None, include=files)` 在内存中测 E2 #1，`report(morfs=files)`，沿用上文六模块 | `280 passed, 1 warning in 15.02s`。`TOTAL 1673 313 81%`。开关及指令 98%，流水线 85%，提示 71%，金额 94%，核验 82%，脚本 78% |

`tests/test_answer_quality.py:77–89` 通过。另调用 `build_system_prompt()`，v5 的 off、facts 保留“只有补查时才需要换说法”，all 输出“主体、行为、受损对象、情境和后果，分开查询各自规则及例外”，并要求缺直接依据时逐项说明边界。工具段一致。

**补充回放日志**。使用 v5、all 和 `tests/test_answer_quality_retry.py:350–361,416–424` 的真实 `Verifier.verify` 调用。#15–17 复用 `scope_review` 的题面及第 1136 条引用，未特别指定时事实为“各方都签了名。”。#18 沿用该测试的两个引用和问题。以下各组均实际执行，`pass` 表示核验器放行。

| 互审 | 对照输入 | 实际输出和预期 |
|---|---|---|
| #15 | “遗嘱各方逐页签名并注明年月日时，符合这一形式要求。”在逗号后补入“该遗嘱” | 原句 `pass` 原样返回。补主语后 `pass` 并输出“遗嘱各方逐页签名并注明年月日时，该遗嘱尚不足以认定形式合规。”。应保留条件结论。 |
| #16 | “这份遗嘱形式上符合要求。根据你提供的事实，遗嘱人和见证人均已在每一页签名。”删去“已” | 原稿 `retry consistency`。删字后 `pass`，同稿出现“请确认是否满足‘每一页签名’的要求”和“根据你提供的事实，遗嘱人和见证人均在每一页签名。”。应退回。 |
| #17 | 答案“这份遗嘱形式上符合要求。”。事实依次为“共三页，各方都签了名。”“共三页，各方在每一页上都签了名。”“共三页，每一页上各方都签了名。” | 三次均 `pass`，只有第一、三次出现“请确认是否满足‘每一页签名’的要求”。仅第一种需要追问。 |
| #18 | “两条规定均有故意或者重大过失的例外，”依次接“紧急救助也一样。”“但这种说法不成立。”“但两条的适用场景不同。”“这是错误的。” | 依次 `retry consistency`、`pass`、`pass`、`retry consistency`。后两项预期相反，场景不同没有撤回共同例外，明确否定应保留。 |

### 术语补充与事实范围复审

实现审查方，2026-12-23。独立核对 `git status --porcelain`、`git diff --stat`、`git diff -- app/loop/protocol.py` 和 `tests/_tmp/qa-terms-compare/last-change.diff:1–181`，按当前源码执行。`docs/preregister/qa-answer-quality-terms.md:7–13` 限定不新增查询或模型调用。未外调、未启封。E2 #2–3 和真实对照不在本轮范围内。

以下日志均在 `tests/_tmp/qa-terms-review-1798027548/`。解释器、离线环境同上，`COVERAGE_FILE`、Ruff 缓存和回放轨迹使用该目录。命令退出码见 `status.log`。

| 核验项 | 结果 | 命令或证据 |
|---|---|---|
| E2 #1 | `302 passed, 1 warning in 20.14s` | 主单 E2 #1 八模块，`e2-1.log:12` |
| 全量一次 | `2 failed, 3221 passed, 2 skipped, 1 warning in 225.98s`，退出 1。`tests/test_admin_data.py:45`、`tests/test_identity_e2e.py:392` 预期 200，实际 401。原命令未列跳过原因。 | `py -m pytest -o addopts='' -q --tb=line --ignore=tests/_tmp`，`full.log:46–55,63–65` |
| 两项单跑 | `2 passed, 1 warning in 6.07s`，退出 0。首次全量仍为失败，原因和关联性未证实。 | `py -m pytest -o addopts='' -q --tb=no tests/test_admin_data.py::test_reset_user_password_revokes_sessions tests/test_identity_e2e.py::test_change_password_revokes_other_sessions`，`full-failed-pair.log:8` |
| Ruff | `All checks passed!` | `py -m ruff check . --extend-exclude .superpowers --extend-exclude tests/_tmp --cache-dir tests/_tmp/qa-terms-review-1798027548/ruff-cache`，`ruff.log:1` |
| 定向覆盖率 | `302 passed, 1 warning in 19.16s`，1696 条语句、312 条未覆盖，合计 82% | 上文六模块 `py -m coverage run --include=<六文件逗号分隔> -m pytest` 加 E2 #1 同参数，`py -m coverage report`，`cov-test.log:12`、`coverage.log:3–10` |
| #15–18 | 14 个对照均符合预期。条件句保留，有无“已”的归因断言均退回。总页数和编号仍追问，两种逐页语序均不追问。场景转折退回，明确否定放行。 | `probes.log:1–14`、`tests/test_answer_quality_retry.py:407–464` |
| 版本与幂等 | 默认及 v1–v4、v6–v17 不补词。v5 all 独立检索和计划均保留原词，组合词与已有词不重复追加。 | `probes.log:15–21`、`tests/test_answer_quality.py:92–129` |
| 参数与用户事实 | `Decision.args`、原生调用消息、运行时问题和检索器 `question` 不变。普通计划加一次补查，两态均 6 次检索、3 次驱动决策。 | `app/loop/engine.py:653,730,1303–1309`、`app/loop/protocol.py:1579`、`probes.log:22–27` |
| 本地 BM25 | “好意同乘”和“免费搭车”补词后第 1217 条从前十外到首位，“自甘风险”补词后第 1176 条从前十外到首位。仅为三个检索词的本地对照。 | `probes.log:28–33` |
| #20 查询次数 | 完全相同的两条查询均只执行一次。第二条改为“好意 同乘”后，facts 实际 1 次、all 实际 2 次，驱动决策均 2 次。另以 7 条输入检查截断，两态均不超过 6 条，all 的重复项挤掉“重大过失”。 | `budget.log:1–6`。项目根按上文离线环境执行 `py - < tests/_tmp/qa-terms-review-1798027548/replay.txt` 可重放，驱动和返回条文固定，使用实际 `Engine.run`。 |

`app/loop/protocol.py:841–848` 在去重前按连续字面补词。`app/loop/engine.py:602,1471–1479` 去掉空格再比较时两项已不同，因而多执行一次检索。`app/answer_quality.py:22–36` 只追加术语，不含条号、结论或额外外调入口。#20 已提请主控裁定，未启动实现回边。

### 查询预算复核

实现审查方，2026-12-23。只复核 #20。依据 `git status --porcelain`、`git diff --stat`、`tests/_tmp/qa-terms-compare/budget-review.diff:1–106`、同目录 `before-budget/app/answer_quality.py:28–36` 及当前实现。本轮在并行工作区离线执行，未外调、未启封。上节保留此前全量失败与跳过记录。当前结果不推断前次原因，真实验证由主控单独归档。

`app/answer_quality.py:28–38` 在 all 下以与 `app/loop/engine.py:1471–1479` 相同的字母数字键检查概念和已有术语，原词保留。等价输入追加相同词，仍可在第 602 行截断前合并。未加检索动作、错误出口和模型调用。`tests/test_answer_quality.py:132–145`、`tests/test_answer_quality_retry.py:467–509` 覆盖标点、既有术语、调用次数与满额保序。#20 已闭环。

日志位于 `tests/_tmp/qa-budget-review-1798029163/`。解释器及离线环境同前。各项最终退出 0，见 `status.log`。pytest 均仅有同一 FastAPI 依赖弃用警告。

| 项目 | 本轮输出 | 命令或证据 |
|---|---|---|
| 修订前后对照 | 两项异写由 2 次恢复 1 次，含其他概念的计划由 4 次恢复 3 次。满额保留第六项“重大过失”。460 组变体检查同键、幂等和参数均通过。 | `py - < tests/_tmp/qa-budget-review-1798029163/compare-utf8.txt`，`compare-utf8.log`。辅助对照首版误以末项推断去重结果，第二次管道编码错误，最终按原计划去重后首项顺序逐项对照，保留各次状态。 |
| 原引擎反例 | facts 和 all 的同词、空格异写、满额三组分别实际检索 1、1、6 次。每组驱动 2 次，末项保留，原 args 和用户问题一致。 | 同上节 `py - < tests/_tmp/qa-terms-review-1798027548/replay.txt`，`replay.log:1–6` |
| 双文件 | `88 passed, 1 warning in 6.41s` | `py -m pytest -o addopts='' -q tests/test_answer_quality.py tests/test_answer_quality_retry.py`，`pair.log` |
| E2 #1 | `309 passed, 1 warning in 12.17s` | 主单 E2 #1 八模块原命令，`e2-1.log:12` |
| 覆盖率 | `309 passed, 1 warning in 16.02s`，1697 条语句、312 条未覆盖，合计 82% | 同上节六模块定向命令，`cov-test.log:12`、`coverage.log:3–10` |
| Ruff | `All checks passed!` | `py -m ruff check . --extend-exclude .superpowers --extend-exclude tests/_tmp --cache-dir tests/_tmp/qa-budget-review-1798029163/ruff-cache`，`ruff.log:1` |
| 全量一次 | `3272 passed, 1 warning in 191.17s (0:03:11)`。失败 0、跳过 0，`-rs` 无跳过原因。 | `py -m pytest -o addopts='' -q --tb=line --ignore=tests/_tmp -rs`，`full.log:47–53` |
