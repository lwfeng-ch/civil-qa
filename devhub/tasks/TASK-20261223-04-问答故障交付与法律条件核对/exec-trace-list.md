# 互审记录 · TASK-20261223-04

> **审查方填写；被审方不得改动本文件。**
> 每行记录一条审查发现从提出到复检闭环的结果。

## 一、方案互审（编码前）

| # | 轮次 | 位置 | 维度 | 问题 · 依据 | 修复 · 变更 | 复审结论 |
|:--:|:--:|---|---|---|---|---|
| 1 | 2 | B1、B6、C1 F2 第2点、C3、D1 #5 | 影响面 | 闸前必修。FC 独立发送和回退遗漏预算检查。`fc.py:163–176,203–210` | 已补 FC 发送与回退共用截止时刻及假时钟回归设计。 | 方案已闭环。`task-info.md:125,175,195,236,262` |
| 2 | 1 | B1、B6、C1 请求边界 | 影响面 | 编码期对齐。入口熔断有独立出口。`chat.py:338–339,412–413`、`admin.py:191–194,230–231` | D4 #3 已列同步及流式原契约验证。 | 已记入编码要求。`task-info.md:313` |
| 3 | 1 | C1 F4 第1点、D1 #8、#10 | 更优解 | 编码期对齐。裁窗影响依据可见性，计划副本需计入提示增量。`engine.py:192–204,454–457,1238–1244`、`pipeline.py:208–217` | D4 #4 已列可见原文与三处提示计量。 | 已记入编码要求。`task-info.md:313` |
| 4 | 1 | C1 F4 第1、3点、D1 #9 | 更优解 | 编码期对齐。旧提示要求只删标注，提前收口依赖超限计数。`protocol.py:628–629,692`、`engine.py:825–829` | D4 #5 已列候选提示调整与超限计数保留。 | 已记入编码要求。`task-info.md:313` |

## 二、实现互审（编码后）

| # | 轮次 | 位置 | 维度 | 问题 · 依据 | 修复 · 变更 | 复审结论 |
|:--:|:--:|---|---|---|---|---|
| 1 | 2 | `app/loop/driver.py:200`、`app/loop/fc.py:214`、`app/loop/gemini.py:261`、`app/nvidia.py:102` | 影响面 | 客户端初始化消耗预算后沿用旧超时。 | 四处在发送前调用 `app/consultation.py:78` 重算余量。 | 已闭环。`tests/_tmp/qa-p0/review-r2/coverage-tests.log:65–76` |
| 2 | 2 | `app/consultation.py:92–102`、`app/verify/consultation_facts.py:137–145` | 影响面 | 全角标题误丢用户更正。 | 入口及规则层只过滤已知流程前缀。 | 已闭环。`coverage-tests.log:77,182–187` |
| 3 | 2 | `app/loop/degraded.py:21–41` | 更优解 | 死亡年份更正覆盖立遗嘱时间。 | 区分两个事件的日期。 | 已闭环。`coverage-tests.log:78–85` |
| 4 | 2 | `app/verify/consultation_facts.py:94–97` | 影响面 | 十二个月被读为二个月。 | 匹配完整月数并统一转数值。 | 已闭环。`coverage-tests.log:188–191`、`beta-actual.json` |
| 5 | 2 | `app/verify/consultation_facts.py:205–216` | 影响面 | 后置的无关条件遮蔽此前无条件肯定。 | 按主张位置截取限定语。 | 已闭环。`coverage-tests.log:192–194`、`beta-actual.json` |
| 6 | 2 | `app/verify/consultation_plan.py:204–211` | 影响面 | 重复挂第577条绕过解除合同的依据核对。 | 有引文时按本项实际引文复核追加主张。 | 已闭环。`coverage-tests.log:195–198`、`beta-actual.json` |
| 7 | 2 | `app/verify/verdict.py:758–773`、`tests/test_consultation_review.py:438–449` | 验证未过 | 初验两项失败，剥离引文抢先返回导致超限诊断丢失。 | 冻结版先判超限，再判未超限时的支撑剥离。 | 已闭环。`coverage-tests.log:199–202`、`independent-check.json`（T09、T46） |
| 8 | 2 | `app/loop/degraded.py:62–80,96–100,128–140`、`tests/test_consultation_delivery.py:403–435` | 更优解 | F1 追加复核。多路首位重复，C1 旧候选漏掉一项直接依据。 | `revision-3` 按当前原问顺序保留各主题已核实的直接依据。 | 已闭环。本轮无新增审查发现。`tests/_tmp/qa-p0/review-r3/topics.log:9–16`、`matrix-check.json` |
