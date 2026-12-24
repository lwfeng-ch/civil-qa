# 互审记录 · TASK-20261223-05

## 一、方案互审（编码前）

| # | 轮次 | 位置 | 维度 | 问题 · 依据 | 修复 · 变更 | 复审结论 |
|:--:|:--:|---|---|---|---|---|
| 1 | 1 | B3、B4、C1 接入第 2 点、C3 | 影响面 | 闸前必修。规划输入缺效力状态时会被当作有效。 | 工厂传递状态，试点将缺值或失效记为依据缺口，关态沿用旧筛选。见 task-info.md:127,134,144,170,183。 | 第 2 轮通过，已闭环 |
| 2 | 1 | C1 甲乙协议、接入第 3 点、D1 #2–3 | 影响面 | 闸前必修。第 1176 条仅比第一款会漏报第二款漂移。 | 按版本审计全文，旧视图派生第一款，单测仅第二款变化。见 task-info.md:153,171,202–203。 | 第 2 轮通过，已闭环 |
| 3 | 1 | C1 接入第 4 点、D1 #8 | 影响面 | 闸前必修。直调验收器缺少历史传入约定。 | 每臂设开关后在请求上下文中直调，与双模式共用历史，方案要求核对更正及本问次数。见 task-info.md:172、evaluate.py:86–103。 | 第 2 轮通过，已闭环 |
| 4 | 1 | B6、C1 接入第 4 点、D1 #8 | 影响面 | 闸前必修。新四条独立题无法检出旧六条共同漂移。 | 旧六条迁移前 480 组计数和摘要与预注册一致，锁版后按原组合单独复放。见 qa-legal-rules.md:17、legacy.py:53–75、task-info.md:144,172,223。 | 第 2 轮通过，已闭环 |
| 5 | 1 | C1 接入第 2 点、D1 #6–7 | 更优解 | 编码期对齐。普通零引已先退回，寒暄豁免和有引缺证需分测。见 verdict.py:619–624,819–833。 | 待记 D4。保留 no_citation 反馈，另测局部删引、展示截断和试点单开耗尽出口。 | 待核对 |
| 6 | 1 | C1 判定与反馈、D1 #4 | 更优解 | 编码期对齐。主体与更正作用域尚无示例。见 task-info.md:151,159–164。 | 待记 D4。以同一事实键的不同当事人和不同借款作对照，限定更正对象，歧义留未知。 | 待核对 |

## 二、实现互审（编码后）

| # | 轮次 | 位置 | 维度 | 问题 · 依据 | 修复 · 变更 | 复审结论 |
|:--:|:--:|---|---|---|---|---|
| 1 | 1 | app/verify/legal_rule_trial.py:173–230 | 影响面 | 第二笔更正曾覆盖第一笔交付。 | 按借款事项隔离事实，未指定多笔中的哪一笔时保留未知。 | 第 2 轮已闭环，test_legal_rule_trial.py:148–163 |
| 2 | 1 | app/verify/legal_rule_trial.py:311–320,337–358 | 影响面 | 甲沉默曾能支持乙接受继承。 | 按答稿点名的当事人筛选身份证据及表示。 | 第 2 轮已闭环，test_legal_rule_trial.py:167–177 |
| 3 | 1 | app/verify/legal_rule_trial.py:259–261,323–348 | 越界 | 历史借条曾触发当前买卖合同的第 679 条检查。 | 按当前合同类型和主张限定借贷语境。 | 第 2 轮已闭环，test_legal_rule_trial.py:180–203 |
| 4 | 1 | app/verify/legal_rule_trial.py:298–320,352–358 | 影响面 | 句尾条件曾使答稿事实覆盖用户陈述。 | 仅使用命题之前的明确条件推演，保留原事实。 | 第 2 轮已闭环，test_legal_rule_trial.py:206–213 |
| 5 | 1 | app/verify/legal_rule_trial.py:285–289、app/verify/verdict.py:532–540 | 影响面 | 中文错引曾借其他句的正确引文通过。 | 复用引文解析器，同稿删引时回查原稿。 | 第 2 轮已闭环，test_legal_rule_trial.py:216–221、test_legal_rules_integration.py:92–98 |
| 6 | 1 | app/corpus/parser.py:51–57、app/verify/legal_rules.py:53–58、app/loop/evidence.py:32 | 影响面 | 原始行缺状态或标识异常曾被默认值掩盖。 | 反序列化保留异常标记，试点核源和规划拒认。 | 第 2 轮已闭环，test_legal_rules_integration.py:125–156 |
| 7 | 1 | app/loop/degraded.py:83–105,148–156、app/loop/engine.py:1571–1576、app/loop/pipeline.py:310–317 | 影响面 | 漂移法源曾从排序回填及耗尽出口重新展示。 | 排序和双模式展示前过滤受管法源，保留原池诊断。 | 第 2 轮已闭环，test_legal_rules_integration.py:112–121,172–209 |
| 8 | 1 | app/verify/consultation_plan.py:42–51 | 影响面 | 工厂新增状态曾改变关态旧规划筛选。 | 仅试点启用严格状态筛选，保留旧规划行为。 | 第 2 轮已闭环，test_legal_rules_integration.py:160–167、review-final/probes.log |
| 9 | 2 | tests/test_legal_rule_trial.py:291,306,336 | 影响面 | 上版收集后新增的语言边界、约定更正和事实溯源测试有 28 例失败。 | 修订语言识别、指代及更正范围，三组扩至 58 例。 | 本次修订已闭环，58/58，见 review-transfer/language.log:8。旧证据保留在 review-final/groups.log |
| 10 | 2 | app/verify/legal_rule_trial.py:67–72 | 影响面 | “房东对续住有不同意见”曾被识别成无异议。 | 分开识别反对和无异议，补正反措辞对照，见 tests/test_legal_rule_trial.py:352。 | 安全补丁已闭环，两模式拒绝错误结论并保留正确稿，见 review-safety/probes.log:1–5。上版见 review-transfer/delivery.log:1–6 |
| 11 | 2 | app/verify/legal_rule_trial.py:248–264 | 影响面 | 甲乙依次陈述后更正甲为不确定，曾误撤乙的事实。 | 撤回前解析更正对象，补陈述顺序及未点名对照，见 tests/test_legal_rule_trial.py:365,379。 | 安全补丁已闭环，交换甲乙顺序与更正对象均符合预期，见 review-safety/probes.log:6–13。上版见 review-transfer/delivery.log:7–12 |
