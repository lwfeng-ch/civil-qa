# 一条法条如何进入可引用的证据

[返回诊断](../00-features.md) · 实线表示处理顺序，虚线表示索引依赖或诊断信息。

```mermaid
flowchart TD
  I["语料解析与索引构建<br/>app/cli.py:38"] -.-> L["词法与可选向量检索<br/>app/retrieval/hybrid.py:537"]
  C["问答中的实际查询<br/>app/loop/engine.py:1303"] --> Q["执行检索<br/>app/retrieval/hybrid.py:474"]
  D["独立诊断与意图分析<br/>app/api/admin.py:142"] --> X["准备诊断候选深度<br/>app/retrieval/hybrid.py:921"]
  X --> Q
  Q --> L
  L --> F["排名融合、编章先验和条号处理<br/>app/retrieval/hybrid.py:588"]
  F --> R["按条件精排或保留融合序<br/>app/retrieval/hybrid.py:635"]
  R -->|问答| P["汇入问答证据<br/>app/loop/engine.py:653"]
  R -->|诊断| T["展示命中与原文<br/>app/api/admin.py:147"]
  L -.-> H["当前状态与历史故障<br/>app/retrieval/hybrid.py:756"]
  R -.-> H
```

**证据边界。** `cmd_ingest` 建立条文主表、文本和检索索引。浏览法条与重建索引分开。词法检索、显式条号、向量与精排提供不同信号。编章先验用作排序信号。向量不可用时仍可走词法，精排异常时保留融合结果。`health` 区分主动停用、候选不足、服务故障和过去的错误，见 `app/retrieval/hybrid.py:756-795`。

**诊断边界。** 实际问答的 `search` 事件已携带 `retrieval` 健康快照，见 `app/loop/engine.py:1314-1323`。独立的 `diagnose` 取配置候选深度的两倍，接口再按入参截取。返回 `query`、`intent` 和 `hits`，见 `app/retrieval/hybrid.py:915-937`、`app/api/admin.py:141-150`。用户原文、模型实际查询和事后拟定的查询可能不同。事后重查只能证明该次重查的结果。

**分析建议。** 对必要依据缺失逐条记录检索状态、查询、实际候选、证据池、最终引用和结论支撑。先分清没召回、未进入可见证据、未引用和引用后用错。后两种应优先检查作答与核验。活跃状态和错误历史需分列。若持续维护法规版本，复现时还要记录索引和法条生效版本。

依赖包括本地索引和按配置启用的外部向量、精排服务。本次未建库或发起检索。
