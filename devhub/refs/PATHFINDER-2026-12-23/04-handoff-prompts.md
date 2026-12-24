# 后续讨论可复用的问题

[返回诊断](00-features.md) · [架构取舍](03-unified-proposal.md)

以下是可独立讨论的题目。优先级和边界供评审，尚未转开发。引用均为此次快照。

## 评测归因和报告

```text
/make-plan 参考 devhub/refs/PATHFINDER-2026-12-23/01-flowcharts/evaluation.md 与 05-evidence.md，评估以 app/judge.py:427 的派生判定作为检查项分类入口。对照 app/verify/verdict.py:610、app/judge.py:379、app/eval_report.py:15、:102、:163、app/eval_analysis.py:249。将执行终止、已修正引用、未知检查和内容待核分开。让 scripts/run_eval.py:934 与 app/eval_report.py:119 仅引用有来源的本批统计和对照。列出混合原因、旧记录和不同样本规模的验证方式。保留历史判定及原始检查项，不用过滤样本提高指标。只给评审建议。
```

## 检索健康和比较条件

```text
/make-plan 参考 devhub/refs/PATHFINDER-2026-12-23/01-flowcharts/retrieval.md 与 evaluation.md。以 app/retrieval/hybrid.py:756 的健康状态为来源，对照 app/loop/engine.py:1314、app/eval_worker.py:29、:81、scripts/run_eval.py:1369、app/eval_store.py:375、web/src/components/EvalCharts.vue:21。提出按搜索记录允许的状态类别、按题汇总、比较时检查可比条件的最小方案。保留禁用、故障、恢复、未知的差异。不得传原始错误、私有轨迹和凭据。只做分析，不发起网络请求或真实评测。
```

## 咨询交付和重试统计

```text
/make-plan 参考 devhub/refs/PATHFINDER-2026-12-23/01-flowcharts/consultation.md 与 operations.md。评估以 app/api/chat.py:214 附近的共用交付逻辑服务 :295 和 :366 两个入口。结合 app/loop/engine.py:756、:1516、app/observe/context.py:57、app/api/quality.py:87、web/src/views/Dashboard.vue:68 界定首答、重交、拒答和降级。保留内部与外显结果、用量只记一次、同步响应与 SSE 各自的生命周期。提供离线对照思路，保留引擎和私有评测之间的隔离，只给评审建议。
```

## 问答内容与回归样本

```text
/make-plan 参考 devhub/refs/PATHFINDER-2026-12-23/01-flowcharts/consultation.md、evaluation.md 及 TASK-20261223-02 的 D4 和 A4。以 app/eval.py:117 的题级执行为复盘入口，联系 app/eval_worker.py:65、app/gold_tiers.py:231、app/api/admin.py:531 评估补充每轮必要事实、关键结论与引用支撑的人工复核记录。区分公开例题、经匿名化和人工标注的反馈、独立保留题。沿用现有问答验收边界，不新增重复任务，不读取保留样本，不修改评分或启用候选。
```
