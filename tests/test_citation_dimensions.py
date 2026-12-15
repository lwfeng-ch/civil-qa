"""引用选择 · 论证维度清单（v7）的回归守卫（2026-11-15）。

对应 `reports/引用选择-维度清单-2026-11-15.md` §0 预注册：

  1. `dimensions` 是**可选**字段：进 `TOOLS.args`，但不进 function calling schema 的 `required`；
  2. `Decision.dimensions` 容忍字符串 / 字典 / 中文键名 / 缺字段，且缺省时行为与 v6 一致；
  3. `dimension_gaps` 只用线上可得的正文（维度串 / 答案 / 条文正文 / 已引正文），
     且 G2/G3/G4 一门都不放宽；
  4. 开关默认关，关闭时恒返回空——**反事实自检**：把判据放宽或把开关打开，
     下面的断言必须变红，否则说明判定根本没生效。

铁律：本文件离线、不触网（`tests/conftest.py` 已注入 `CIVIL_QA_OFFLINE=1`）。
"""
from __future__ import annotations

from app.loop import citation as cit
from app.loop.protocol import (
    OPTIONAL_ARGS,
    PROMPTS,
    TOOLS,
    Decision,
    build_system_prompt,
    tools_schema,
)

#: 一条真实条文：与维度「保证方式未约定」字面部分重合，但答案里没有它。
ART = (
    "《民法典》#第686条",
    "当事人在保证合同中对保证方式没有约定或者约定不明确的，按照一般保证承担保证责任。",
)
DIM = "保证方式未约定"


# ---------------- 1. 协议：可选字段 + 同源 schema ----------------


def test_submit_answer_has_optional_dimensions():
    assert "dimensions" in TOOLS["submit_answer"]["args"]
    assert "dimensions" in OPTIONAL_ARGS


def test_schema_required_excludes_optional():
    entry = next(t for t in tools_schema() if t["function"]["name"] == "submit_answer")
    params = entry["function"]["parameters"]
    assert "dimensions" in params["properties"]
    assert "dimensions" not in params["required"], "dimensions 必须可选，否则等于强制每条答案都交维度"
    assert params["required"] == [
        a for a in TOOLS["submit_answer"]["args"] if a not in OPTIONAL_ARGS
    ]


def test_dimensions_schema_is_array_of_objects():
    entry = next(t for t in tools_schema() if t["function"]["name"] == "submit_answer")
    items = entry["function"]["parameters"]["properties"]["dimensions"]["items"]
    assert items["type"] == "object"
    assert list(items["properties"]) == ["dim", "refs"]
    assert items["required"] == ["dim"]


# ---------------- 2. 提示词版本 ----------------


def test_prompt_v7_registered_and_has_dimension_clause():
    assert "v7" in PROMPTS
    text = build_system_prompt("v7")
    assert "论证维度" in text
    assert "论证维度纪律" in text
    assert "{{TOOLS}}" not in text, "占位符必须被真实工具列表替换"


def test_prompt_v5_is_untouched_snapshot():
    """v1–v6 是不可改的历史快照：维度纪律只能出现在 v7 及以后。"""
    for v in ("v5", "v6"):
        assert "论证维度纪律" not in build_system_prompt(v), v


def test_prompt_version_default_unchanged():
    """默认版本守卫：口径以 `tests/test_prompt_contract.py::test_default_version_is_v5` 为准。

    历史：本用例原断言 v4，但 `app/loop/protocol.py:249-256` 已于 2026-11-24 依据 E1
    实验证据（v5 相对 v4：gold_cover +0.133、citation_precision +0.055、citation_recall
    +0.077、kp +0.040，completion −1 题）把默认切到 v5，并保留 `CIVIL_QA_PROMPT=v4`
    逐位回退。两处守卫一个断言 v4、一个断言 v5 会互相打架，故此处对齐 v5。
    断言强度不降：仍然禁止默认版本被无声改动。
    """
    from app.loop.protocol import PROMPT_VERSION

    assert PROMPT_VERSION == "v5", "默认版本改动必须同步 test_prompt_contract 与本用例"


# ---------------- 3. Decision.dimensions 容错 ----------------


def test_decision_dimensions_absent_is_empty():
    assert Decision("submit_answer", {"answer": "a"}).dimensions == []


def test_decision_dimensions_tolerates_shapes():
    assert Decision("submit_answer", {"answer": "a", "dimensions": DIM}).dimensions == [
        {"dim": DIM, "refs": []}
    ]
    mixed = Decision(
        "submit_answer",
        {
            "answer": "a",
            "dimensions": [
                {"dim": "构成要件", "refs": "《民法典》#第577条"},
                {"维度": "抗辩与例外"},
                {"dim": "   "},
                3,
            ],
        },
    )
    assert mixed.dimensions == [
        {"dim": "构成要件", "refs": ["《民法典》#第577条"]},
        {"dim": "抗辩与例外", "refs": []},
    ]


def test_decision_dimensions_capped_at_five():
    raw = [{"dim": f"维度{i}"} for i in range(9)]
    assert len(Decision("submit_answer", {"answer": "a", "dimensions": raw}).dimensions) == 5


# ---------------- 4. 判据（四门，只放松一门就会红） ----------------


def test_dimension_gaps_finds_uncovered_dimension():
    gaps = cit.dimension_gaps([{"dim": DIM, "refs": []}], "结论：按一般保证承担责任。", [ART])
    assert [g.candidate_id for g in gaps] == [ART[0]]


def test_dimension_gaps_skips_when_answer_covers_dimension():
    """G2：答案已覆盖该维度时必须跳过（放宽这一门就会把噪声补引放进来）。"""
    assert cit.dimension_gaps([{"dim": DIM, "refs": []}], ART[1], [ART]) == []


def test_dimension_gaps_skips_already_cited():
    assert cit.dimension_gaps(
        [{"dim": DIM, "refs": []}], "结论：按一般保证承担责任。", [ART], cited_ids={ART[0]}
    ) == []


def test_dimension_gaps_empty_without_dimensions_or_candidates():
    assert cit.dimension_gaps([], "结论", [ART]) == []
    assert cit.dimension_gaps([{"dim": DIM}], "结论", []) == []
    assert cit.dimension_gaps([{"dim": ""}, {"dim": "  "}], "结论", [ART]) == []


def test_dimension_gaps_respects_limit():
    pool = [
        ("《民法典》#第686条", ART[1]),
        ("《民法典》#第687条", "当事人在保证合同中约定，债务人不能履行债务时，由保证人承担保证责任的，为一般保证。"),
    ]
    gaps = cit.dimension_gaps([{"dim": DIM, "refs": []}], "结论：按一般保证承担责任。", pool, limit=1)
    assert len(gaps) == 1, "每题最多补 1 条（§0.3）"


def test_disabling_g2_would_change_result():
    """反事实：**关掉** G2 后同一输入就会判成缺口 —— 证明 G2 真的在起作用。

    方向务必看清：G2 的语义是「答案已覆盖该维度 → 跳过」，所以关掉它的办法是
    **把阈值抬到 1.0 以上**（任何覆盖率都达不到，永不跳过）；反过来把阈值压到 0
    等于声明「必定已覆盖」，跳过得更多 —— 那是收紧，不是放宽。
    第一版我正是写成了 kp_threshold=0.0，测试报 `[] != []`，被这条反事实自检抓住。
    这条错误本身留档：反事实自检不只验实现，也验作者对判据方向的理解。
    """
    disabled = cit.GateConfig(kp_threshold=1.01)
    assert cit.dimension_gaps([{"dim": DIM, "refs": []}], ART[1], [ART]) == []
    assert cit.dimension_gaps([{"dim": DIM, "refs": []}], ART[1], [ART], cfg=disabled) != []


# ---------------- 5. 开关默认关（关掉逐位等于改动前） ----------------


def test_switch_off_returns_empty(monkeypatch):
    monkeypatch.delenv(cit.SWITCH_ENV, raising=False)
    assert cit.switch_on() is False
    assert (
        cit.runtime_dimension_hints([{"dim": DIM, "refs": []}], "结论：按一般保证承担责任。", [ART]) == []
    )


def test_switch_on_returns_hint(monkeypatch):
    monkeypatch.setenv(cit.SWITCH_ENV, "1")
    hints = cit.runtime_dimension_hints(
        [{"dim": DIM, "refs": []}], "结论：按一般保证承担责任。", [ART]
    )
    assert hints == [ART[0]]


# ---------------- 6. 引擎侧补引：默认关 = 逐位不变 ----------------

ANS = "结论：按一般保证承担责任。"


def test_augment_off_returns_same_string(monkeypatch):
    monkeypatch.delenv(cit.SWITCH_ENV, raising=False)
    assert cit.augment_answer_with_dimensions(ANS, [{"dim": DIM}], [ART]) == ANS


def test_augment_on_appends_one_ref_without_touching_body(monkeypatch):
    monkeypatch.setenv(cit.SWITCH_ENV, "1")
    out = cit.augment_answer_with_dimensions(ANS, [{"dim": DIM}], [ART])
    assert out == ANS + f'<ref id="{ART[0]}"/>'
    assert out.startswith(ANS), "正文一个字都不许改"


def test_augment_respects_max_refs(monkeypatch):
    monkeypatch.setenv(cit.SWITCH_ENV, "1")
    ans = '结论。<ref id="《民法典》#第1条"/>'
    assert cit.augment_answer_with_dimensions(ans, [{"dim": DIM}], [ART], max_refs=1) == ans


def test_augment_skips_already_cited(monkeypatch):
    monkeypatch.setenv(cit.SWITCH_ENV, "1")
    ans = f'结论。<ref id="{ART[0]}"/>'
    assert cit.augment_answer_with_dimensions(ans, [{"dim": DIM}], [ART]) == ans


def test_augment_without_dimensions_is_noop(monkeypatch):
    monkeypatch.setenv(cit.SWITCH_ENV, "1")
    assert cit.augment_answer_with_dimensions(ANS, [], [ART]) == ANS
    assert cit.augment_answer_with_dimensions(ANS, [{"dim": DIM}], []) == ANS
