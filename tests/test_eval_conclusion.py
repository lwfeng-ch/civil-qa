# -*- coding: utf-8 -*-
"""结论一致性评估：默认关闭、禁用词、解析容错与 κ 计算的回归守卫。

为什么这些用例重要
------------------
1. **默认关闭必须逐位不变**：开关关时不发请求、返回 None，否则会给每一次
   评估跑批偷偷加上 100 次 LLM 调用（7 分钟 / 5.5 万 token），且不会有人发现。
2. **解析失败绝不默认 consistent**：静默把「模型输出格式坏了」算成「结论正确」，
   是本文档开头警告的那类「指标不报错、只是变好看」的失效模式。
3. **κ 方向不能搞反**（`_kappa` 的 weighted 分支里 Po 与 Pe 必须用同一权重）：
   搞反了会得到看似合理的数字，无法从结果上察觉。
"""
from __future__ import annotations

from app import eval_conclusion as ec


# ---------------------------------------------------------------- L0 结论句抽取


def test_extract_prefers_explicit_conclusion_line():
    ans = (
        "依据：无民事行为能力人造成他人损害的，由监护人承担侵权责任。\n"
        "结论：培训机构承担全部责任，善意帮助的小朋友不担责。\n"
        "适用条件与例外：略。"
    )
    got = ec.extract_conclusion(ans)
    assert got.startswith("结论：")
    assert "培训机构承担全部责任" in got


def test_extract_falls_back_to_first_body_line():
    ans = "可以主张返还，路径是效力待定。\n依据：第19条……"
    assert ec.extract_conclusion(ans).startswith("可以主张返还")


def test_extract_skips_disclaimer_and_quote_lines():
    ans = (
        "> 以上内容基于公开法条自动检索生成，仅供参考，不构成法律意见。\n"
        "结论：不成立。"
    )
    got = ec.extract_conclusion(ans)
    assert got.startswith("结论："), got


def test_extract_empty_answer_returns_empty():
    assert ec.extract_conclusion("") == ""
    assert ec.extract_conclusion("   \n\n  ") == ""


def test_extract_truncates_to_max_chars():
    ans = "结论：" + "很" * 2000
    assert len(ec.extract_conclusion(ans, max_chars=100)) == 100


# ---------------------------------------------------------------- 非实质作答排除


def test_non_substantive_status_excluded():
    """give_up/degraded/blocked 不是「结论错」，是「没结论」，必须排除出分母。

    实测事故（全量 100 题）：T20(give_up)、T22/T23(degraded，transport_failure
    限流) 被 judge 判 contradict 并计入分母，把基础设施故障算成法律结论错误。
    """
    for st in ("give_up", "degraded", "blocked"):
        assert ec.is_substantive_answer("结论：某答案", st) is False, st


def test_refusal_template_detected_without_status():
    """即使没传 status，也要能从拒答模板文本识别出来。"""
    for txt in (
        "抱歉，本次回答未能通过引用核验。……本系统暂不作答。",
        "抱歉，本次回答未能完成。系统在第 6 轮触发资源门控……暂不作答。",
        "",
        "   ",
    ):
        assert ec.is_substantive_answer(txt) is False, repr(txt)


def test_real_answer_is_substantive():
    assert ec.is_substantive_answer("结论：学校应当承担侵权责任。", "passed") is True


def test_judge_skips_non_substantive_without_calling(monkeypatch):
    """关键守卫：非实质作答时不得调用 judge（省 token，且避免污染分母）。"""
    monkeypatch.setenv(ec.SWITCH_ENV, "1")
    called = []
    out = ec.judge_conclusion(
        "问题", "金标准结论", "抱歉，本次回答未能完成……暂不作答。",
        chat_fn=lambda p: called.append(p) or '{"verdict":"contradict"}',
        status="degraded",
    )
    assert out is None
    assert called == []


# ---------------------------------------------------------------- L0 依据段抽取


def test_extract_basis_keeps_article_numbers():
    """C3 法域判定依赖依据段的条号，必须抽出来。"""
    ans = (
        "结论：可以维权。\n"
        "依据：\n"
        "- 录音制作者享有许可他人复制的权利<ref id=\"《著作权法》#第44条\"/>。\n"
        "- 未经许可构成侵权<ref id=\"《著作权法》#第10条\"/>。\n"
        "适用条件与例外：略。"
    )
    basis = ec.extract_basis(ans)
    assert "著作权法" in basis and "第44条" in basis
    # 不该把后续小节吞进来
    assert "适用条件" not in basis


def test_extract_basis_falls_back_to_full_text():
    """没有「依据：」标记时回退全文，宁多喂不可漏判法域。"""
    ans = "结论：可以维权。\n- 依《著作权法》第44条享有权利。"
    basis = ec.extract_basis(ans)
    assert "著作权法" in basis


def test_extract_basis_skips_disclaimer():
    ans = "依据：依《民法典》第1023条。\n> 以上内容仅供参考，不构成法律意见。"
    assert "不构成法律意见" not in ec.extract_basis(ans)


def test_prompt_contains_basis_for_domain_error_detection():
    """守卫：prompt 必须同时含结论与依据，否则 T34 类法域错误会漏判。"""
    p = ec.build_prompt(
        "AI语音包能维权吗",
        "能。声音保护参照肖像权（第1023条第2款）。",
        "结论：可以维权，构成侵权。",
        "依据：- 《著作权法》第44条 录音制作者权。",
    )
    assert "【待评答案的结论】" in p
    assert "【待评答案的依据】" in p
    assert "著作权法" in p
    assert "第1023条" in p


def test_prompt_guards_against_negation_form_gold():
    """守卫 T28 类误判：金标准「不行」是在回答提问者的主张，不等于当事人无权利。

    实测事故（2026-11-24 全量）：T28 问题「撕了悬赏启事不想给钱，行吗？」，
    金标准「不行。……完成该行为的人可以请求其支付」= 必须支付；
    答案「能，应当支付」本与之一致，却被 judge 判成 C4 矛盾。
    根因：judge 只比「不行 vs 能」的字面极性，没有先还原命题。
    prompt 必须显式要求「把金标准还原成当事人应当/不应当为某行为的命题再比」。
    """
    p = ec.build_prompt(
        "我把悬赏启事撕了不想给钱，行吗？",
        "不行。完成该行为的人可以请求其支付（第499条）。",
        "能，应当支付酬谢。",
        "依据：《民法典》第499条。",
    )
    assert "第 0 步" in p, "必须保留防极性误判的第 0 步"
    assert "还原" in p and "命题" in p
    # 反面要求必须写明：此时答案与金标准一致，不得判 contradict
    assert "不得判 contradict" in p


# ---------------------------------------------------------------- 开关默认关


def test_switch_off_by_default(monkeypatch):
    monkeypatch.delenv(ec.SWITCH_ENV, raising=False)
    assert ec.switch_on() is False


def test_switch_on_accepts_truthy(monkeypatch):
    for v in ("1", "true", "YES", "on"):
        monkeypatch.setenv(ec.SWITCH_ENV, v)
        assert ec.switch_on() is True
    monkeypatch.setenv(ec.SWITCH_ENV, "0")
    assert ec.switch_on() is False


def test_judge_off_makes_no_call(monkeypatch):
    """开关关闭时，即使注入了 chat_fn 也不得被调用（避免偷偷发请求）。"""
    monkeypatch.delenv(ec.SWITCH_ENV, raising=False)
    called = []
    out = ec.judge_conclusion(
        "问题", "标准结论", "结论：某答案", chat_fn=lambda p: called.append(p) or "{}"
    )
    assert out is None
    assert called == []


def test_judge_requires_gold_conclusion(monkeypatch):
    """题集没有 conclusion 字段时必须返回 None，不能拿空金标准去硬判。"""
    monkeypatch.setenv(ec.SWITCH_ENV, "1")
    called = []
    out = ec.judge_conclusion("问题", "", "结论：某答案", chat_fn=lambda p: called.append(p) or "{}")
    assert out is None
    assert called == []


def test_judge_requires_chat_fn(monkeypatch):
    """无 chat_fn 时返回 None（离线环境不发起网络调用）。"""
    monkeypatch.setenv(ec.SWITCH_ENV, "1")
    assert ec.judge_conclusion("问题", "结论", "结论：答案") is None


def test_judge_on_calls_once_with_prompt(monkeypatch):
    monkeypatch.setenv(ec.SWITCH_ENV, "1")
    prompts = []

    def fake(p):
        prompts.append(p)
        return '{"verdict": "contradict", "rule": "C1", "reason": "漏算上限"}'

    out = ec.judge_conclusion("问", "不能按6万算", "结论：可以要6万", chat_fn=fake)
    assert out is not None and out.verdict == "contradict" and out.rule == "C1"
    assert len(prompts) == 1
    # prompt 必须同时含金标准与待评答案，否则 judge 无外部参照（退化为自评）
    assert "不能按6万算" in prompts[0]
    assert "可以要6万" in prompts[0]


# ---------------------------------------------------------------- 解析容错


def test_parse_plain_json():
    v = ec.parse_verdict('{"verdict": "partial", "rule": "P1", "reason": "漏限定"}')
    assert v and v.verdict == "partial" and v.rule == "P1" and v.score == 0.5


def test_parse_json_in_code_fence():
    raw = '```json\n{"verdict": "contradict", "rule": "C2", "reason": "主体错配"}\n```'
    v = ec.parse_verdict(raw)
    assert v and v.verdict == "contradict"


def test_parse_survives_trailing_text():
    raw = '这是我的判断：{"verdict": "consistent"} 以上。'
    v = ec.parse_verdict(raw)
    assert v and v.verdict == "consistent"


def test_parse_regex_fallback_when_not_json():
    v = ec.parse_verdict('verdict: contradict 理由：主体错了')
    assert v and v.verdict == "contradict"


def test_parse_chinese_labels():
    assert ec.parse_verdict("结论不一致").verdict == "contradict"
    assert ec.parse_verdict("部分一致").verdict == "partial"


def test_parse_chinese_negation_not_swallowed_by_substring():
    """真实缺陷守卫：中文「不一致」包含「一致」、「不正确」包含「正确」。

    第一版实现按别名表顺序做子串匹配，「结论不一致」被 `一致` 先命中 →
    判成 consistent，把错误答案判成正确。这是本模块最危险的一类误判，
    必须用否定式优先匹配锁死。
    """
    cases = {
        "结论不一致": "contradict",
        "完全错误": "contradict",
        "与标准结论不相容": "contradict",
        "不正确": "contradict",
        "部分正确": "partial",
        "不完整": "partial",
        "结论一致": "consistent",
        "完全正确": "consistent",
    }
    for text, want in cases.items():
        v = ec.parse_verdict(text)
        assert v is not None, text
        assert v.verdict == want, f"{text!r} -> {v.verdict}, want {want}"


def test_parse_garbage_returns_none_never_consistent():
    """关键守卫：解析失败必须返回 None，**绝不默认 consistent**。"""
    for bad in ("", "   ", "我不知道", "???"):
        assert ec.parse_verdict(bad) is None, repr(bad)


def test_parse_normalizes_unknown_rule():
    v = ec.parse_verdict('{"verdict": "partial", "rule": "X9"}')
    assert v and v.rule == "none"


def test_verdict_is_ordered_for_weighted_kappa():
    assert ec.VERDICT_ORDER["contradict"] < ec.VERDICT_ORDER["partial"] < ec.VERDICT_ORDER["consistent"]
    assert ec.VERDICT_SCORE["contradict"] < ec.VERDICT_SCORE["partial"] < ec.VERDICT_SCORE["consistent"]


# ---------------------------------------------------------------- κ


def test_kappa_perfect_agreement():
    a = ["consistent", "partial", "contradict", "consistent"]
    assert ec.quadratic_weighted_kappa(a, list(a)) == 1.0


def test_weighted_kappa_penalizes_far_errors_more():
    """同为不一致，跨两档的错误必须比相邻档扣更多。

    用例构造的坑（第一版写错，红的是用例不是实现）：第一版让一方恒定全
    `consistent`、另一方只有 2 个偏离，边缘分布极度集中 → Pe 接近 1，
    κ 在两个分支都退化为 0.0，无法区分。必须用**两边都均衡分布**的样本，
    κ 才有区分力（实测均衡样本：near 0.8421 > far 0.5714）。
    """
    a = ["consistent", "consistent", "consistent", "partial", "partial", "contradict"]
    near = ["consistent", "consistent", "partial", "partial", "partial", "contradict"]
    far = ["consistent", "partial", "partial", "contradict", "contradict", "contradict"]
    kw_near = ec.quadratic_weighted_kappa(a, near)
    kw_far = ec.quadratic_weighted_kappa(a, far)
    assert kw_near is not None and kw_far is not None
    assert kw_near > kw_far, (kw_near, kw_far)


def test_kappa_returns_none_on_degenerate_input():
    assert ec.cohen_kappa([], []) is None
    assert ec.cohen_kappa(["consistent"], []) is None
    # 双方都恒定同一标签 → pe == 1，κ 无定义
    assert ec.quadratic_weighted_kappa(
        ["consistent"] * 5, ["consistent"] * 5
    ) is None or ec.quadratic_weighted_kappa(["consistent"] * 5, ["consistent"] * 5) == 1.0


def test_binary_merge_is_not_wrong_not_correct():
    """退化口径必须合并 partial+contradict，且不能被叫作 correct。"""
    got = ec.to_binary(["consistent", "partial", "contradict"])
    assert got == ["consistent", "wrong", "wrong"]


# ---------------------------------------------------------------- 汇总


def test_summarize_excludes_unjudged_from_denominator():
    rows = [
        {"id": "T01", "conclusion_verdict": "consistent"},
        {"id": "T06", "conclusion_verdict": "contradict"},
        {"id": "T15", "conclusion_verdict": "partial"},
        {"id": "T20", "conclusion_verdict": None},
    ]
    s = ec.summarize_verdicts(rows)
    assert s["conclusion_n_judged"] == 3
    assert s["conclusion_n_unjudged"] == 1
    assert s["conclusion_consistency_rate"] == round(1 / 3, 4)
    assert s["conclusion_not_wrong_rate"] == round(2 / 3, 4)
    assert s["conclusion_contradict_ids"] == ["T06"]
    assert s["conclusion_partial_ids"] == ["T15"]


def test_summarize_all_unjudged_reports_none_not_zero():
    """全没判出时必须报 None，不能报 0（0 会被读成“全错”）。"""
    s = ec.summarize_verdicts([{"id": "T01", "conclusion_verdict": None}])
    assert s["conclusion_consistency_rate"] is None
    assert s["conclusion_n_judged"] == 0


def test_summarize_empty_input():
    s = ec.summarize_verdicts([])
    assert s["conclusion_consistency_rate"] is None


# ---------------------------------------------------------------- M1 扩展：双序 / 交叉 / 退化路径 / content_ok

def test_build_prompt_swapped_only_reorders_sections():
    """双序形态：仅两段位置不同、其余逐字符一致。"""
    base = ec.build_prompt("q", "gold", "ans", "basis")
    swap = ec.build_prompt("q", "gold", "ans", "basis", swapped=True)
    assert base != swap
    assert base.replace("\n", "\x00") != swap.replace("\n", "\x00")
    # 段落内容一致（字符集合一致）
    assert sorted(base) == sorted(swap)
    # 顺序差异：用带内容的段落锚点（指令文本里也出现段落名，不能用裸段名定位）
    assert swap.index("【待评答案的结论】ans") < swap.index("【标准结论】gold")
    assert base.index("【标准结论】gold") < base.index("【待评答案的结论】ans")
    # rubric 与判定指令不变
    assert ec.RUBRIC in swap
    assert "只输出一行 JSON" in swap


def test_build_prompt_default_identical_to_legacy():
    """不传 swapped 时输出与旧形态逐位一致（快照守卫）。"""
    p = ec.build_prompt(
        "AI语音包能维权吗",
        "能。声音保护参照肖像权（第1023条第2款）。",
        "结论：可以维权，构成侵权。",
        "依据：- 《著作权法》第44条 录音制作者权。",
    )
    assert "【问题】AI语音包能维权吗" in p
    assert "【标准结论】能。声音保护参照肖像权" in p
    assert "【待评答案的结论】结论：可以维权" in p
    assert "【待评答案的依据】依据：- 《著作权法》" in p


def test_build_prompt_swapped_truncation_limits_unchanged():
    """截断上限（answer ≤1500 / basis ≤1200）两序一致。"""
    long_answer = "x" * 3000
    long_basis = "y" * 3000
    for swapped in (False, True):
        p = ec.build_prompt("q", "g", long_answer, long_basis, swapped=swapped)
        body = p.split("【待评答案的结论】")[1]
        answer_part = body.split("【待评答案的依据】")[0]
        assert len(answer_part.strip()) == 1500
        basis_part = body.split("【待评答案的依据】")[1].split("【标准结论】")[0]
        assert len(basis_part.strip()) == 1200


def test_judge_bidirectional_conservative_merge():
    """综合规则取保守档：consistent + contradict → contradict。"""
    responses = [
        '{"verdict": "consistent", "rule": "none", "reason": "A"}',
        '{"verdict": "contradict", "rule": "C3", "reason": "B"}',
    ]
    calls = iter(responses)
    v = ec.judge_bidirectional(
        "q", "gold", "结论：某结论",
        chat_fn=lambda p: next(calls),
        env={"CIVIL_QA_CONCLUSION_JUDGE": "1", "CIVIL_QA_JUDGE_SWAP": "1"},
        status="passed",
    )
    assert v is not None
    assert v.order_a.verdict == "consistent"
    assert v.order_b.verdict == "contradict"
    assert v.final.verdict == "contradict"  # 保守取更低档
    d = v.to_dict()
    assert d["order_a"]["verdict"] == "consistent"
    assert d["order_b"]["verdict"] == "contradict"
    assert d["final"]["verdict"] == "contradict"


def test_judge_bidirectional_parse_failed_counts_as_contradict():
    """任一序解析失败按该序 contradict 记（不静默当 consistent）。"""
    responses = [
        "完全不是 JSON 格式的输出",
        '{"verdict": "consistent", "rule": "none", "reason": "ok"}',
    ]
    calls = iter(responses)
    v = ec.judge_bidirectional(
        "q", "gold", "结论：某结论",
        chat_fn=lambda p: next(calls),
        env={"CIVIL_QA_CONCLUSION_JUDGE": "1", "CIVIL_QA_JUDGE_SWAP": "1"},
        status="passed",
    )
    assert v is not None
    assert v.order_a.verdict == "contradict"  # 解析失败 → 保守档
    assert "无法解析" in v.order_a.reason
    assert v.final.verdict == "contradict"


def test_judge_bidirectional_both_unparsed_returns_none():
    """两序均失败返回 None（归入 judge_unparsed，绝不默认 consistent）。"""
    v = ec.judge_bidirectional(
        "q", "gold", "结论：某结论",
        chat_fn=lambda p: "garbage 乱码",
        env={"CIVIL_QA_CONCLUSION_JUDGE": "1", "CIVIL_QA_JUDGE_SWAP": "1"},
        status="passed",
    )
    assert v is None


def test_judge_bidirectional_switch_off_returns_none():
    """SWAP 开关关闭时返回 None（调用方退化为存量单序 judge_conclusion）。"""
    v = ec.judge_bidirectional(
        "q", "gold", "结论：某结论",
        chat_fn=lambda p: '{"verdict": "consistent"}',
        env={"CIVIL_QA_CONCLUSION_JUDGE": "1", "CIVIL_QA_JUDGE_SWAP": ""},
        status="passed",
    )
    assert v is None


def test_judge_bidirectional_guards_mirror_judge_conclusion():
    """金标准缺失 / 非实质作答 / 结论句为空 → None（与 judge_conclusion 同前置）。"""
    env = {"CIVIL_QA_CONCLUSION_JUDGE": "1", "CIVIL_QA_JUDGE_SWAP": "1"}
    assert ec.judge_bidirectional("q", "", "结论：x", chat_fn=lambda p: p, env=env) is None
    assert ec.judge_bidirectional(
        "q", "g", "结论：x", chat_fn=lambda p: p, env=env, status="give_up"
    ) is None
    assert ec.judge_bidirectional("q", "g", "", chat_fn=lambda p: p, env=env) is None


def test_cross_validate_agreement_and_disagreement():
    rows_a = [
        {"id": "T01", "verdict": "consistent"},
        {"id": "T02", "verdict": "partial"},
        {"id": "T03", "verdict": "contradict"},
        {"id": "T04", "verdict": "consistent"},
    ]
    rows_b = [
        {"id": "T01", "verdict": "consistent"},
        {"id": "T02", "verdict": "partial"},
        {"id": "T03", "verdict": "consistent"},
        {"id": "T05", "verdict": "contradict"},  # 非交集题不进分母
    ]
    rep = ec.cross_validate(rows_a, rows_b)
    assert rep.n_compared == 3
    assert abs(rep.agreement_rate - 2 / 3) < 1e-3  # round(2/3, 4) = 0.6667
    assert rep.disagreement_ids == ["T03"]
    assert not rep.self_enhancement_risk


def test_cross_validate_empty_intersection_returns_zero():
    rep = ec.cross_validate([{"id": "T01", "verdict": "consistent"}],
                            [{"id": "T99", "verdict": "consistent"}])
    assert rep.n_compared == 0
    assert rep.agreement_rate is None
    assert "交集为空" in rep.note


def test_cross_validate_self_enhancement_risk_flagged():
    """judge 与生成模型同源（共享族名 token）→ 风险标记 + 报告显式标注。"""
    rep = ec.cross_validate(
        [{"id": "T01", "verdict": "consistent"}],
        [{"id": "T01", "verdict": "consistent"}],
        judge_model="nvidia/nemotron-3.5-bolt-e4b",
        generator_model="nvidia/nemotron-3.5-bolt-e4b",
    )
    assert rep.self_enhancement_risk is True
    assert "self-enhancement" in rep.note

    rep2 = ec.cross_validate(
        [{"id": "T01", "verdict": "consistent"}],
        [{"id": "T01", "verdict": "consistent"}],
        judge_model="gemini-2.0-flash",
        generator_model="nvidia/nemotron-3.5-bolt-e4b",
    )
    assert rep2.self_enhancement_risk is False


def test_cross_validate_low_agreement_note():
    """一致率 <0.8 → 分歧题全部进入复核清单（note 显式提示）。"""
    a = [{"id": f"T{i}", "verdict": "consistent"} for i in range(10)]
    b = [{"id": f"T{i}", "verdict": "contradict"} for i in range(10)]
    rep = ec.cross_validate(a, b)
    assert rep.agreement_rate == 0.0
    assert len(rep.disagreement_ids) == 10
    assert "0.8" in rep.note


def test_kappa_degradation_path_three_regions():
    assert ec.kappa_degradation_path(0.8609, 0.661) == "three_tier"
    assert ec.kappa_degradation_path(0.5, 0.7) == "binary"
    assert ec.kappa_degradation_path(0.3, 0.9) == "manual"
    assert ec.kappa_degradation_path(None, 0.9) == "manual"


def test_kappa_degradation_path_boundaries():
    """边界值逐例断言：0.6/0.4 闭区间口径 + CI 恰跨阈。"""
    assert ec.kappa_degradation_path(0.6, 0.6) == "three_tier"
    assert ec.kappa_degradation_path(0.6, 0.5999) == "manual"  # CI 跨阈下界
    assert ec.kappa_degradation_path(0.4, None) == "binary"
    assert ec.kappa_degradation_path(0.3999, 0.9) == "manual"
    assert ec.kappa_degradation_path(0.9, None) == "manual"  # CI 缺失视为跨阈
    # 确定性：同输入恒同输出
    for kw, cl in ((0.75, 0.7), (0.45, 0.4), (0.2, 0.1)):
        assert ec.kappa_degradation_path(kw, cl) == ec.kappa_degradation_path(kw, cl)


def _content_rows():
    return [
        {"id": "T01", "status": "passed", "conclusion_verdict": "consistent"},
        {"id": "T02", "status": "passed", "conclusion_verdict": "partial"},
        {"id": "T03", "status": "passed", "conclusion_verdict": "contradict"},
        {"id": "T04", "status": "give_up", "conclusion_verdict": None},
        {"id": "T05", "status": "passed", "conclusion_verdict": "consistent"},
    ]


def test_content_ok_rate_basic_and_fail_ids():
    stats = ec.compute_content_ok_rate(_content_rows())
    # passed ∧ consistent：T01/T05 → 2/5
    assert stats.rate == 0.4
    assert stats.n_denominator == 5
    assert stats.n_ok == 2
    assert stats.fail_ids == ["T02", "T03"]

def test_content_ok_rate_always_le_completion():
    """content_ok ≤ completion 恒成立（分母同为 n 的结构保证）。"""
    stats = ec.compute_content_ok_rate(_content_rows())
    completion = sum(1 for r in _content_rows() if r["status"] == "passed") / len(_content_rows())
    assert stats.rate <= completion


def test_content_ok_rate_none_when_no_judged():
    stats = ec.compute_content_ok_rate([{"id": "T01", "status": "give_up", "conclusion_verdict": None}])
    assert stats.rate is None  # 不进主表


def test_content_ok_rate_supports_nested_conclusion_field():
    """兼容 merge 后 row 形态：conclusion.verdict。"""
    rows = [
        {"id": "T01", "status": "passed", "conclusion": {"verdict": "consistent"}},
        {"id": "T02", "status": "passed", "conclusion": {"verdict": "contradict"}},
    ]
    stats = ec.compute_content_ok_rate(rows)
    assert stats.rate == 0.5
    assert stats.fail_ids == ["T02"]

