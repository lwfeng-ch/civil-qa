# 互审记录 · TASK-20261223-01

> 审查方填写，被审方不得改动本文件。每行记录一条发现从提出到复检闭环的结果。
> 复审结论为已闭环、不接受（已复核，理由成立）或僵持转人工。已上线、已回滚时不得留未闭环行。

## 一、方案互审（编码前）

| # | 轮次 | 位置 | 维度 | 问题 · 依据 | 修复 · 变更 | 复审结论 |
|:--:|:--:|---|---|---|---|---|
| 1 | 1 | B3、B6、C1 F1/F5 | 越界 | 闸前必修。题集、报告仅入库与纪要三 #6、#9 及四不符 | B3、C1 已恢复私有 JSONL 和 MD，补发布失败与快照恢复 | 已闭环（第 2 轮）。task-info.md:201、239，10-impact-analysis.md:29–33、48、54，20-technical-design.md:11–12，eval.md:18、87 |
| 2 | 1 | B1 F3、C1 F3、C3 | 影响面 | 闸前必修。空根时外调仍自建共享轨迹，见 recorder.py:117–152 | C1、C3 已覆盖独立外调根，D3 增加观测开关对照 | 已闭环（第 2 轮）。task-info.md:341、436，20-technical-design.md:32–38，10-impact-analysis.md:45 |
| 3 | 1 | C1 F3、D1 #12 | 影响面 | 闸前必修。遗漏前置拦截和强制作答，见 engine.py:284–292、1245–1279 | C1 已补无 final、强制重试及事件字段白名单 | 已闭环（第 2 轮）。20-technical-design.md:40–44，eval.md:61，10-impact-analysis.md:52 |
| 4 | 1 | B1 F5、C1 F5、接口 F5 | 越界 | 闸前必修。个人库缺管理员角色检查，见 models.py:56–61、217、226 | 接口已统一权限点、管理员角色、本人 ID 和保存审计 | 已闭环（第 2 轮）。task-info.md:177、298，eval.md:72–75、80–81，10-impact-analysis.md:55 |
| 5 | 1 | C1 F2/F5、接口 F5 | 越界 | 闸前必修。服务密钥缺独立信任来源，见 admin.py:363–374、453 | C1 已规定部署绑定，覆盖新旧真实评测、服务探测和分析 | 已闭环（第 2 轮）。20-technical-design.md:25、58–61，eval.md:64、79，10-impact-analysis.md:55 |
| 6 | 1 | C1 F5、接口 F5 | 影响面 | 闸前必修。自定义来源和同名换站确认不明，见 keystore.py:211–218、267–283 | 接口已规定 custom 存储键、目标版本和覆盖确认 | 已闭环（第 2 轮）。task-info.md:342，20-technical-design.md:62，eval.md:77–81，10-impact-analysis.md:55、57 |
| 7 | 1 | B1 F2、B6、C1 F2 | 影响面 | 闸前必修。新批次共享问答锁、熔断和检索冷却，见 runtime.py:105–114 | C1 已独立装配批次引擎，B6 增加并发问答与故障隔离 | 已闭环（第 2 轮）。task-info.md:174、279、295，20-technical-design.md:23–25，10-impact-analysis.md:49 |
| 8 | 1 | C1 F2、接口 F2–F4 | 影响面 | 闸前必修。配置变化会阻塞仅补报告的续跑 | C1、接口已区分补题和仅补报告，后者直接读快照 | 已闭环（第 2 轮）。20-technical-design.md:28、56，eval.md:50，10-impact-analysis.md:54 |
| 9 | 1 | D3 页面联验 | 影响面 | 闸前必修。原离线开关未覆盖独立分析请求，见 config.py:586–588 | C3、D3 已增加隔离进程、断网限制及分析替身 | 已闭环（第 2 轮）。task-info.md:343、425–439，10-impact-analysis.md:58 |
| 10 | 1 | C1 边界、D1 #10 | 更优解 | 编码期对齐。关服时停止领题的时机不明 | D4 #2 已记录关服停止领题、检查点及进程交接 | 已闭环（第 2 轮）。task-info.md:374、459，20-technical-design.md:26–27，10-impact-analysis.md:50 |
| 11 | 1 | C1 F4、接口 F2–F4 | 更优解 | 编码期对齐。历史列表缺纪要六要求的通过率 | D4 #3 及 Run 已列验收通过率与分母，区分进度和合格率 | 已闭环（第 2 轮）。task-info.md:396、460，eval.md:45、58、62，10-impact-analysis.md:46、57 |
| 12 | 1 | C1 F3、D1 #6 | 更优解 | 记录备查。保留完整判定避免从旧行复算丢失过量引用，见 judge.py:597、772 | 保留 C1 原方案 | 无需变更 |

## 二、实现互审（编码后）

| # | 轮次 | 位置 | 维度 | 问题 · 依据 | 修复 · 变更 | 复审结论 |
|:--:|:--:|---|---|---|---|---|
| 1 | 1 | app/api/admin.py:292–300 | 越界 | 闸前必修。旧执行流未使用核验副本 | 已统一模式和受信驱动装配 | 已闭环（第 2 轮）。tests/test_eval_jobs.py:248，E5 #1 |
| 2 | 1 | app/eval_worker.py:147–169 | 影响面 | 闸前必修。中断写入失败遗留活动行 | 持锁重试，提交中断后才放行 | 已闭环（第 2 轮）。tests/test_eval_jobs.py:280，E5 #1 |
| 3 | 1 | app/eval_import.py:100–101、149–152 | 影响面 | 闸前必修。小数误删和空编号条目 | 已区分小数并校验拆条结果 | 已闭环（第 2 轮）。tests/test_eval_import.py:35，E5 #1 |
| 4 | 1 | app/eval_worker.py:31、85–89 | 影响面 | 闸前必修。真实意图字段遗漏 | 按实际法域、路由和置信度投影 | 已闭环（第 2 轮）。tests/test_eval_results.py:84，EvalProcess.vue:10，E5 #2、#4 |
| 5 | 1 | web/src/evalState.mjs:36–39 | 更优解 | 闸前必修。验收 pass、retry 未区分 | verify 已按验收语义翻译并保留原码，整题 passed 独立 | 已闭环（第 2 轮）。EvalProcess.vue:39，tests/test_eval_ui.mjs:90，E5 #4 |
| 6 | 1 | app/eval_analysis.py:65、123–145、167–179 | 影响面 | 闸前必修。其他模型取代默认分析模型 | 默认 NVIDIA 独立解析，其他服务显式选择 | 已闭环（第 2 轮）。tests/test_eval_analysis.py:33，E5 #3 |
| 7 | 1 | web/src/components/EvalReports.vue:15–45、61–98、125 | 影响面 | 闸前必修。旧响应可串批 | 已绑定批次和请求代次，切换即作废 | 已闭环（第 2 轮）。tests/test_eval_ui.mjs:99、112、126，E5 #3 |
| 8 | 1 | web/src/components/EvalReports.vue:146 | 更优解 | 闸前必修。原报告链接默认选 full | 已显式选 base，失败保留上次成功版本 | 已闭环（第 2 轮）。tests/test_eval_ui.mjs:145，tests/test_eval_analysis.py:111，E5 #3 |
| 9 | 1 | web/src/components/EvalDataset.vue:36–50、87 | 更优解 | 闸前必修。翻页错误被弹窗遮挡 | 已在弹窗内单独提示并保留当前页 | 已闭环（第 2 轮）。tests/test_eval_ui.mjs:159，E5 #1 |
| 10 | 1 | app/eval_store.py:390–424 | 影响面 | 闸前必修。报告提交失败缺补偿 | 已复核库中版本后回收未引用文件 | 已闭环（第 2 轮）。tests/test_eval_analysis.py:143，E5 #1 |
| 11 | 1 | tests/test_eval_jobs.py:177、200、248 | 影响面 | 闸前必修。异常继续、并发问答和旧流切换缺回归 | 补中题失败、熔断隔离和旧驱动绑定用例 | 已闭环（第 2 轮）。tests/test_eval_analysis.py:33，E5 #1、#4 |
| 12 | 2 | web/src/evalState.mjs:37–39 | 更优解 | 记录备查。最终交付 final.pass 仍显示“其他原因（pass）”，验收和整题结论正确 | 可为 final.pass 补“交付成功”并保留原码 | 已记录。app/loop/engine.py:1503–1510，E5 #4，engine-acceptance.log:81、86、91 |
| 13 | 2 | tests/test_run_final_verdict.py:189、205，tests/test_citation_select.py:180 | 验证未过 | 记录备查。全量首次缺 3 份副本夹具，2 失败、1 跳过 | 仅向隔离副本补齐原文件并核对一致性，定向复跑三项 | 已闭环（第 2 轮）。full.log:43–117，fixtures.log:1–3，fixture-recheck.log:8 |
