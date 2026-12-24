# TASK-20261223-01 验证证据

## E5 实现互审第 2 轮

2026-12-23，执行人为实现互审方。对应[主单 E2](../task-info.md#e2-验证方式)和[台账第二节](../exec-trace-list.md#二实现互审编码后)。本节保存本轮执行结果。E1、E2 和回滚步骤仍以主单为准。

使用项目 `.venv/Scripts/python.exe`（3.11.18）。在 `tests/_tmp/quality-review/` 核对实际工作目录、无 `.env`、索引存在、28 个代码及依赖文件与主仓库逐字节一致。临时目录、测试库、日志及构建输出均位于隔离副本。构建沿用副本中同版本的 `@rollup/wasm-node` 4.64.10。下表日志均相对项目根 `tests/_tmp/quality-review/tests/_tmp/review-round2/`。

| 验证项 | 本轮实际输出或核对结果 | 证据 |
|---|---|---|
| E2 #1 定向 Python | 按 D3 三组命令另加 `-rs`。37 passed、69 passed、71 passed，共 177 passed，未跳过。各有 1 条依赖弃用警告 | `d3-1.log:8`、`d3-2.log:8`、`d3-3.log:8` |
| E2 #1 组件 | `node --test tests/test_eval_ui.mjs`，11 passed，0 failed，0 skipped。包含实际 Vue 组件、迟到响应、翻页错误和下载链接 | `node.log:12–19` |
| E2 #2 构建 | `python scripts/build_web.py`，built in 2.14s，副本内输出 `web/dist` 404.5 KB | `build.log:44–47` |
| E2 #2 F1 | 12 列模板、坏 CSV 拒绝、100 题 CSV 预览确认和翻页、16 题 XLSX 导入。运行中移除返回 409，软移除后仍可导出 | `browser.log:3–6、27`，[预览](../screenshots/F1-preview.png) |
| E2 #2 F2 | 8011 独立 Chrome，刷新后第 3/16 题停止，续跑代次 2，前 3 行未变，最终 16 个唯一题序，JSON 汇总一致 | `browser.log:5–8`，[中止](../screenshots/F2-stopped.png) |
| E2 #2 F3 | 两轮独立过程标识、意图、验收标签、应拒答、键盘关闭及末题前缀与全批一致。390 像素视口，页面宽 380，表格容器 322，内容宽 791，横向滚动限于表格 | `browser.log:9–11、17`，[抽屉](../screenshots/F3-turns.png)、[窄屏](../screenshots/F3-narrow.png) |
| E2 #2 F4 | 同版本、同方式、同驱动的两批产生两个趋势点，实际切换浅色和暗色主题 | `browser.log:12–18`，[面板](../screenshots/F4-chart.png)、[趋势](../screenshots/F4-trend-dark.png) |
| E2 #3 F5 | 默认 NVIDIA、目标批次和发送范围可见。探测、首次分析、模拟超时、手动重试依次核验。原文与 JSON 不变，超时保留上次成功版本。人为延迟旧目录、旧报告和旧分析，未覆盖新批次 | `browser.log:19–25`，[分析](../screenshots/F5-analysis.png)、[超时](../screenshots/F5-timeout.png)、[报告](../screenshots/F5-report.png) |
| E2 #3 角色与模型 | 未登录订阅、逐题详情、下载均 401。跨用户 404、缺权 403、默认有无绑定和显式另选可信服务由离线接口用例覆盖。浏览器请求仅到 127.0.0.1:8011，运行异常 0，临时登录文件已清理 | `browser.log:26–30`、`d3-1.log:8`、`d3-3.log:8`，`tests/test_eval_jobs.py:84`、`tests/test_eval_analysis.py:11、33` |
| E2 #4 全量一次 | `python -m coverage run --source=app -m pytest -o addopts='' -q -rs`，退出 1。2 failed, 2995 passed, 1 skipped, 1 warning in 246.69s。两项失败均为副本缺预注册 JSON，一项因缺历史评测产物跳过 | `checks.status:4`、`full.log:43–117` |
| E2 #4 补齐夹具后定向复跑 | 仅向副本补入仓库原有的两份预注册文件和历史评测产物，逐份核对内容一致。只复跑下列三项，3 passed, 1 warning in 0.14s。无剩余失败或跳过，未第二次跑全量 | `fixtures.log:1–3`、`fixture-recheck.log:8` |
| E2 #4 覆盖率 | 唯一全量运行测得 `app` 总体 87%（12245 条语句，1636 条未覆盖）。本次改动的 13 个 Python 产品文件合计 84%（2117 条语句，333 条未覆盖）。项目规范 4.6 未给数值门槛 | `coverage.log:107`、`coverage-changed.log:16` |
| E2 #4 静态扫描 | `python -m ruff check .`，All checks passed! | `ruff.log:1` |
| E2 #4 实际引擎交叉核对 | 断网状态下用副本索引、实际引擎及 normal、fabricate、repealed、no_answer 脚本驱动各跑内置 12 题。逐题核前缀数，末题前缀等于总汇，4 批均完成。信息项保留原始计数，缺陷投影不含 info。验收 pass、retry 翻译正确。最终事件 final.pass 的中文仍为“其他原因”，原码及整题状态保留 | `engine-acceptance.log:1–93`、`tests/test_eval_results.py:40、84` |

两份预注册文件为 `docs/preregister/criteria.schema.json`、`docs/preregister/final-verdict-qa_quality_repair.json`。历史离线夹具为 `reports/eval-v5-full-2026-11-07.json`。复跑仅用以下命令，未改测试或判据。

```bash
python -m pytest tests/test_run_final_verdict.py::test_preregister_schema_valid tests/test_run_final_verdict.py::test_preregister_criteria_field_names_match_artifacts tests/test_citation_select.py::test_pre_registered_gates_reproduce_manual_labels -o addopts='' -q -rs
```

浏览器验证用 `python -m tests.serve_eval_offline --host 127.0.0.1 --port 8011` 及模拟传输。联验驱动首次解析临时文件路径失败，清理该次文件并修正隔离副本内的临时驱动后重新执行。未更改产品或仓库测试代码。未访问线上模型、真实库或现有服务。真实供应商可用性和实际法律回答质量不在本轮结果内。
