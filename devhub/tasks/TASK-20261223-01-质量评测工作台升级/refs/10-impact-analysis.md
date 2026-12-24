# 质量评测工作台的影响范围和验收用例

方案审、实现和回归时按功能查阅。编号对应 [主单 B4、D1](../task-info.md#d1-改动点清单)。接口字段见 [评测接口](../../../api/eval.md)，技术细节见 [设计详档](20-technical-design.md)。

## B1 模块与调用方

| 功能 | 改动、只读及被动影响 | 依据 |
|---|---|---|
| F1 | 新增文件和库记录。内置集沿原路径读取。旧 11 列导出缺类别，提示补列。当前 CSV 的轮次和拒答按实际 12 列恢复 | `app/api/admin.py:259–266`、`data/eval/case_testset_v1.csv:1,746,996`、`scripts/build_testset_100.py:18–59`、`scripts/export_testset_csv.py:25–44` |
| F2 | 原页面从执行流改为提交后订阅。旧流共用评测占用。保护普通问答锁、共享检索器与熔断器，批次独立建实例 | `web/src/views/Eval.vue:35–74`、`web/src/api.js:83,145–159`、`app/api/admin.py:189,227,268–305`、`app/api/runtime.py:22–30,90–114`、`app/retrieval/hybrid.py:304–312,544–557,635–671`、`app/guard/breaker.py:19–29,64–67` |
| F2、F3 | 保留 `run_eval` 调用、默认参数、模式、顺序和结果。抽单题执行与收尾只改变内部组织。原 CLI、旧 SSE 和多轮假引擎均参与回归 | `app/eval.py:73–246`、`app/cli.py:230`、`scripts/run_eval.py:1413–1427`、`tests/test_multiturn_eval.py:78,149,199` |
| F3 | 增加工作台私有作用域，覆盖根、事件、span 和外调。原回调在写盘之后，空根还会触发独立外调轨迹。禁止跨批按轨迹查详情 | `app/loop/trace.py:82–113`、`app/observe/context.py:105–150,215–252,264–279`、`app/observe/recorder.py:99–152`、`app/loop/driver.py:183–212`、`app/observe/store.py:458–471`、`app/api/monitor.py:107–152` |
| F3、F4 | 按原判定保留前缀和终态统计，区分执行失败、法律错误与待核。列表另带验收通过率分母 | `app/judge.py:488–525,553,597,678–817`、纪要六第 87 行、`web/package.json:11–17` |
| F5 | 旧 JSON 结构保留。文件与快照由同一汇总生成。旧 CLI 报告有特定实验常数，不能套入新报告 | `web/src/views/Eval.vue:76–83`、`scripts/run_eval.py:867,931–965,1127`、纪要三第 38、41–42 行及四第 67 行 |
| F5 | 个人库加按版本写入与读取整组绑定的入口。旧调用继续原样工作。保留权限点、管理员身份、本人 ID 与保存审计 | `app/auth/deps.py:152–159,182–204`、`app/api/models.py:30,56–61,217,226,239–253`、`app/auth/keystore.py:195–222,235–283`、`web/src/views/ModelSettings.vue:83–92,120,172` |
| F2、F5 | 当前配置可被在线调整并持久化，服务绑定要在评测域独立校验。原管理台配置及模型设置接口不改 | `app/api/admin.py:363–374,453–459`、`app/config.py:489–528`、`app/loop/providers.py:60–61,173–184` |

## B2 接口和授权

- 新增题集、批次、SSE 订阅、题目详情、报告下载及分析接口。身份取 `app/api/server.py:50–109` 的登录用户，沿用 `app/auth/rbac.py:38,42,131–134` 及 `web/src/main.js:79–81,177–182`。按本人过滤列表和总数，子表关联所属批次。跨人详情、流、控制、下载、分析统一 404，只暴露忙碌布尔值。
- 旧 `GET /api/eval/questions` 与 `GET /api/eval/run` 保留。真实执行增加服务绑定检查，拒绝时用旧 SSE error 形态，无外调。工作台订阅只读，刷新不会新建批次。逐项载荷、错误和权限以 [接口文档](../../../api/eval.md) 为准。

## B3 数据与回滚

字段、默认值、索引以 [主单 B3](../task-info.md#b3-涉及数据表) 为准。建库参照 `app/chat/store.py:71–87` 和 `app/db/migrate.py:79–108`。新增库无旧数据，原认证库无结构调整。

| 资源 | 生成与归属 | 失败与回退 |
|---|---|---|
| `data/eval/sets/<creator_id>/<set_id>.jsonl` | 确认后保存脱敏的有序规范题集，源文件名只显示。ID 来自服务端，原上传不保存 | 预览零写入。失败拒绝整份，缺件按库中快照修复。软移除不影响历史 |
| `reports/eval/<creator_id>/<run_id>/base.md` | 每批一份 UTF-8 原文，随完成发布，库中 `report_md` 保留相同文本 | 末题已提交时失败转中断，按原快照补报告，无模型调用 |
| 同目录 `full-<revision>.md` | 成功分析按服务端生成的版本另存，`analysis_json` 内保留版本与分析，原文不改 | 发布失败仍指向上次成功版本。缺件按原文和已提交分析重建，下载可回退授权快照 |

回退须停接单并让正在执行的题提交检查点，停止服务后核对库、WAL、两个私有目录和备份路径再保全，不删除真实数据。旧代码使用原题集和旧路由。新版本恢复后校验库版本和文件归属，历史数据不回填。已有个人密钥仍由本人管理。禁止将私有目录挂入前端静态资源。

## B4–B6 与 D1 验证明细

用例均为计划新增，编号与主单一一对应。表中测试文件名相对 `tests/`，命令、环境与依赖顺序见主单 D3。

| D1 | 验收与风险 | 测试文件、用例和判据 |
|---|---|---|
| 1 | 首建、重复迁移、并发进程、文件故障 | `test_eval_jobs.py` 的 `test_eval_store_migration_and_owner_lock`，第二进程不得清活动态，首建失败回滚，真实路径零写入 |
| 2 | F5.4 跨人 | `test_eval_jobs.py` 的 `test_eval_scope_matrix`，匿名 401、缺权 403、跨人 404。本人以外的列表、趋势、订阅和忙碌信息不含资源标识 |
| 3 | A6 四页签 | `test_eval_ui.mjs` 的 `test_eval_view_state`，切批、失效响应、空值和零值分开 |
| 4 | F2.3、F3.2 旧行为 | `test_eval_results.py` 的 `test_eval_item_matches_legacy`，CLI、旧 SSE 和工作台同输入的判定、事件外形、历史与成本一致，保留 `stop_on_error` |
| 5 | F3.1、F5.4 外调隔离 | `test_eval_results.py` 的 `test_eval_private_trace_keeps_public_trace`。临时观测库开、关分别叠加普通请求和私有批次。走真实 recorder 与模拟 HTTP 成功、失败及重试，查根、事件、span、独立 external 和轨迹文件。私有原文零命中，普通请求仍按开关记录，作用域异常退出后恢复 |
| 6 | F3.2、F4.1、F5.1 分母 | `test_eval_results.py` 的 `test_eval_prefix_equals_full_judgments`，混合超量引用、空分母、拒答、待核和错误，逐前缀对照 `summarize`，验进度、验收通过率、合格率及历史概览分母 |
| 7 | F1.1–2 严格导入 | `test_eval_import.py` 的 `test_case_csv_xlsx_roundtrip`、`test_import_rejects_entire_file`，现用 CSV 与等价 XLSX 对照 JSONL，覆盖 0/500/501、字节边界、旧表、坏包、公式、重复号、错条号和断轮 |
| 8 | F1.1、F1.3 私有文件 | `test_eval_import.py` 的 `test_preview_revalidate_remove_preserves_run`，预览无文件，确认换包拒绝，写临时文件、改名、提交各处失败均无可见半成品。移除与启动竞争，已停批次仍可续 |
| 9 | F2.1、F2.3 互斥与故障 | `test_eval_jobs.py` 的 `test_start_race_sse_and_row_error`、`test_eval_does_not_block_or_trip_ask`，双启动、旧流竞争、启动失败、单题异常和配置漂移。屏障暂停评测时普通问答仍能完成，双方熔断和冷却状态互不影响 |
| 10 | F2.2 续跑与关服 | `test_eval_jobs.py` 的 `test_stop_restart_resume_once`、`test_shutdown_checkpoint_handoff`，重放代次不重复计分，关服后不领下一题，释放前拒绝接管，下一进程只跑无行题 |
| 11 | F2.1–2 断流 | `test_eval_jobs.py` 与 `test_eval_ui.mjs` 分别验证 `test_sse_replays_committed_rows`、`test_reconnect_without_duplicate_rows`，覆盖首次 GET 与订阅间提交、掉线重连、重复行、切批、关闭页面后后台继续和终态关流 |
| 12 | F3.1–2 事件 | `test_eval_results.py` 的 `test_actual_event_order_and_missing_turns`，逐轮问答、重复检索、前置 blocked 无 final、连续 force_answer 后 forced 验收、后轮异常与脱敏。核对事件实序，不接受任意轨迹标识 |
| 13 | F4.1–2 图表 | `test_eval_results.py` 的 `test_trend_filters_owner_version_mode_driver` 与 `test_eval_ui.mjs` 的 `test_chart_null_samples`，隔离版本、模式、实际驱动、他人和未完成样本 |
| 14 | F5.1、F5.4 文件恢复 | `test_eval_results.py` 的 `test_reports_distinct_safe_and_recoverable`、`test_resume_report_only_after_profile_change`。同日批次、路径与链接拒绝、MD 转义、缺件重建。末题提交后模拟报告失败，换配置重启且移除来源，再续跑时模型、检索、判题调用均为零，行数和原摘要不变 |
| 15 | F5.2、F5.4 角色与绑定 | `test_eval_analysis.py` 的 `test_analysis_credential_binding_and_permissions`、`test_personal_target_version_and_audit`。双权限非管理员隐藏个人目录且读写使用均拒绝。测同名换站、旧选择、并发覆盖、保存审计。在线改站、改模型、改协议及重启后读取持久化错配均拒绝，探测、分析和真实评测不向错站发请求 |
| 16 | F5.2–3 分析 | `test_eval_analysis.py` 的 `test_analysis_first_twenty_and_failure_preserves_report`，0/20/21 样例、超时、空输出、凭据回显、重定向、分析文件或事务失败。旧版本仍可下载，手动重试成功后仅切换分析版本 |
| 17 | F5.1–4 历史 | `test_eval_ui.mjs` 的 `test_report_switch_and_retry_state`，通过率及分母可见，失效目标须重确认，关闭或换站清空临时凭据，失败仍能下载 |
| 18 | A4、A6 贯通 | `test_eval_jobs.py` 的 `test_offline_import_to_report` 加独立 8011 联验。模拟分析成功、失败、重试和下载，断言无外网、无真实库及线上服务写入 |
