# 预注册：全量 100 题对比（2026-12-15）

## 目的
在当前默认配置（Nemotron Ultra）下跑一次全量 100 题，并与历史 v5 全量基线做同题配对描述性对比。

## 口径
- 题集：`data/eval/case_testset_v1.1.jsonl`（100 题，v1.1）
- 生成模型：`config.yaml` 当前配置 `nvidia/nemotron-3-ultra-550b-a55b`（provider openai，`disable_thinking=true`）
- 提示词：v5（默认，指纹 6337726c）
- 检索：`config.yaml` 当前配置；若 vector/rerank 是否 active 的健康检查不通过导致跑批阻断，则本轮指标作废并如实报告
- 运行模式：auto（真实模型）；`CIVIL_QA_OBS=0`（run_eval 默认），轨迹写 `logs/eval`
- 用途声明：`--purpose final_verdict`
- 历史基线：`reports/eval-full-v5-run2-2026-12-09.json`（v1.1、v5、模型 `nvidia/nemotron-3.5-bolt-e4b`）

## 判据与产物
- 产物：`reports/eval-full-v5-ultra-2026-12-15.json`、同名 `.md`、`reports/_full_v5_ultra_2026-12-15.log`
- 本轮与历史基线同时存在「模型不同 + 本轮代码改动」两个差异，因此只做同题配对描述性对比，**不做单变量因果归因**，也不预设“提升”结论。
- 记录核心指标：`completion_rate`、`citation_precision`、`citation_recall`、`key_point_rate`、`gold_hit_rate`、`gold_cover_rate`、`over_cite_excess_rate`、`avg_rounds`、`avg_tokens`、`avg_elapsed`、`errors`、`retrieval_degrade`。
- 若出现模型/基础设施失败或检索降级阻断，如实报告「本轮结果不可用」，保留产物不删除。
