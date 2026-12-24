# TASK-20261223-01 工作记录

## D4 会话记录

2026-12-23 需求方确认本机交付通过。两套本机实例就绪，独立回归见主单 E5，未提交或发布到外部。

回边 1/5 · 方案互审第一轮 · 台账 #1–9 回 4a 补齐文件落点、观测隔离、授权、执行与联验，#10–11 同步对齐。第二轮复审通过。

回边 2/5 · 实现互审第一轮 · 台账二 #1–11 回 4b 修复，工程师累计调用超阈值，会话因阈值换新。第二轮复审通过，三项缺夹具的用例补齐后定向通过。

回边 3/5 · 呈现核对 · 复审备查 #12 已在 `web/src/evalState.mjs` 修订，工程师因会话阈值换新。见 [交付状态](../screenshots/F3-final-status.png)。

回边 4/5 · 实际页面反馈 · 逐题抽屉保留原答，显示时还原连续法条引用、中文事件名和三位小数耗时。`node --test tests/test_eval_ui.mjs` 最终 12/12 通过，[引用和耗时截图](../screenshots/F3-readable-answer.png)已核实。

超出初估主要用于两轮审查修复、实际页面反馈、运行环境隔离与 Windows 构建兼容。采用定向取证、拆分详档、同版本官方 WASM 隔离构建、补回缺失夹具后定向复验。主单 D4 记录时间估算。

## D3 原验证计划

以下为方案确认时的原始计划，执行结果见 [独立验证证据](40-verification-evidence.md)。

**定向验证计划，未执行** 本机按已确认的 uv `.venv`（Python 3.11.18）执行，Windows 开启 UTF-8。用例名及判据见 [影响详档](10-impact-analysis.md)。Python 单点加 `-k 用例名`，Node 用 `--test-name-pattern`。先确认失败命中预期，再要求 exit 0，跳过项另记原因。

```bash
.venv/Scripts/python.exe -m pytest tests/test_eval_import.py tests/test_eval_jobs.py tests/test_migrations.py -o addopts="" -q
.venv/Scripts/python.exe -m pytest tests/test_eval_results.py tests/test_multiturn_eval.py tests/test_judge.py tests/test_judge_semantics.py tests/test_engine.py tests/test_gates.py -o addopts="" -q
.venv/Scripts/python.exe -m pytest tests/test_eval_analysis.py tests/test_keystore.py tests/test_models_api.py tests/test_rbac.py -o addopts="" -q
node --test tests/test_eval_ui.mjs
.venv/Scripts/python.exe scripts/build_web.py
.venv/Scripts/python.exe -m tests.serve_eval_offline --host 127.0.0.1 --port 8011
```

- 保留 `tests/conftest.py:15–66` 离线配置。每例独立临时根，模拟 HTTP、驱动和时钟，屏障控制并发，回收线程。需要索引用 `index_ready`。观测对照用例局部注入临时 `ObsStore` 与关闭态，核查普通请求及私有执行的根、事件、span、独立 external 和文件，结束恢复。覆盖双权限非管理员、同名换站、并发问答、关服接管、断流重放、配置变化后零模型调用补报告。
- 页面联验在隔离源码副本运行末两条命令，副本使用上述解释器的绝对路径。`web/dist/` 仅在副本内生成和提供，保持主服务 8000 及其构建目录不变。联验入口仅在 `tests/`，端口占用即退出。用独立浏览器配置，避免同主机 Cookie 混用。
- 独立进程在导入应用前屏蔽真实凭据及 `.env` 加载，注入一次性测试身份与模拟密钥。`CIVIL_QA_AUTH_DB`、`CIVIL_QA_SESSIONS_DB`、`CIVIL_QA_OBS_DB`、`CIVIL_QA_EVAL_DB`、`CIVIL_QA_TRACE_DIR`、私有题集和报告根均指向同一 `tests/_tmp/` 独立子目录，拒绝越界。设 fake、离线、关闭真实观测和共享 guard。`app/config.py:586–588` 的离线开关只关向量和精排，故另在该进程禁止外部 DNS 和非回环连接，替换模型传输层及目标解析，未命中替身直接失败，禁止回落实网。
- 替身按次返回探测成功、分析成功、超时、重试成功，保留真实授权、采样、报告发布和下载流程。按 A4、A6 在 `http://127.0.0.1:8011/admin/eval` 验证关页重进、旧报告保留、MD 与 JSON 下载、敏感字段零泄露及外连次数为零。全量及 E5 归实现互审。
