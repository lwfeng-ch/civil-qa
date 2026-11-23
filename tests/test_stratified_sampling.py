"""分层抽样与跑批汇总的契约（压缩版）。

题集 `data/eval/case_testset_v1.jsonl` 按 category 顺序排列（single 48 / multi 20 / refuse 12 /
adversarial 12 / cross 8），于是老的 `--limit 24` 只跑前 24 题、**全是 single**：不报错，只让
结论失去代表性。本文件守：正好 n 题且保序去重、24 题覆盖 5 类、配额按占比（±1）且每类不低于
`_MIN_PER_CATEGORY`、同种子可复现、与 bench 逐题同批、`--limit` 旧语义且与 `--stratified` 互斥，
以及降级门控 / meta_speech / 质量分层 / 失败归因 / 可比子集 / over_cite / 配对对比 / overall_ok 口径。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.run_eval import (  # noqa: E402
    _MIN_PER_CATEGORY, _add_comparable_subset, _add_over_cite_by_turn,
    _add_overall_ok_ex_review, _add_paired_delta, _add_quality_tiers, _attribute_failures,
    _classify_degrade, _degrade_banner, _recount_meta_speech, _warn_silent_failures,
    format_coverage, stratify_indices,
)

TESTSET = ROOT / "data" / "eval" / "case_testset_v1.jsonl"
RUN_EVAL = ROOT / "scripts" / "run_eval.py"
COMPARE_MODES = ROOT / "scripts" / "compare_modes.py"
ENV = {**os.environ, "CIVIL_QA_OFFLINE": "1", "CIVIL_QA_OBS": "0",
       "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}


def _items() -> list[dict]:
    return [json.loads(x) for x in TESTSET.read_text(encoding="utf-8").splitlines() if x.strip()]


def _cat(it: dict) -> str:
    return str(it.get("category") or "unknown")


def _counts(items: list[dict], picked: list[int]) -> Counter:
    return Counter(_cat(items[i]) for i in picked)


def _row(id_: str, *, gold=(), cites=(), kp=0.5, status="passed", **kw) -> dict:
    return {"id": id_, "status": status, "gold": list(gold), "citations": list(cites),
            "key_point_rate": kp, **kw}


# -------------------------------------------------------- 配额、保底与覆盖说明


@pytest.mark.parametrize("n", [5, 7, 10, 24, 48])
def test_stratify_returns_exactly_n_sorted_unique(n):
    """正好 n 题、按原顺序、无重复（含 n < 类数×2 的 7 题：早期实现会死循环）。"""
    picked = stratify_indices(_items(), n)
    assert len(picked) == n and picked == sorted(picked) and len(set(picked)) == n


def test_stratify_caps_and_tiny_n_never_exceed_n():
    """n 超题数取尽不补、n=0/空集为空、保底放不下时放弃保底但绝不超额返回。"""
    items = _items()
    assert stratify_indices(items, len(items) + 50) == list(range(len(items)))
    assert stratify_indices(items, 0) == [] and stratify_indices([], 10) == []
    tiny = stratify_indices(items, 7)
    small = [{"id": k, "category": c} for k, c in (("a", "big"), ("b", "big"), ("c", "big"), ("d", "solo"))]
    got = stratify_indices(small, 3)
    assert (len(tiny), len(set(tiny))) == (7, 7)
    assert len(got) == 3 and _counts(small, got)["solo"] <= 1


def test_stratified_24_covers_every_category_with_proportional_quota():
    """24 题必须覆盖全部 5 类（正是 --limit 24 做不到的事），且配额按占比 ±1。"""
    items = _items()
    counts, total = _counts(items, stratify_indices(items, 24)), Counter(_cat(it) for it in items)
    assert set(counts) == set(total)
    for cat, n_total in total.items():
        assert abs(counts[cat] - 24 * n_total / len(items)) <= 1.1, f"{cat} 配额 {counts[cat]} 偏离占比"


@pytest.mark.parametrize(("n", "min_each"), [(10, _MIN_PER_CATEGORY), (24, _MIN_PER_CATEGORY), (24, 3)])
def test_each_category_keeps_min_floor(n, min_each):
    """每类至少 min_each 题（cross 只占 8/100，纯比例在 n=24 时只分到 1 题），且仍正好 n 题。"""
    items = _items()
    picked = stratify_indices(items, n, min_per_category=min_each)
    counts = _counts(items, picked)
    assert len(picked) == n and set(counts) == {_cat(it) for it in items}
    assert all(k >= min_each for k in counts.values()), f"低于保底 {min_each}：{dict(counts)}"


# ------------------------------------------------------------ 可复现与 bench 同批


def test_same_seed_reproducible_and_quota_seed_independent():
    """同种子同一批题（否则对照实验两组数据不可比）；换种子换题，但每类配额不随种子变。"""
    items = _items()
    a = [items[i]["id"] for i in stratify_indices(items, 24, seed=42)]
    b = [items[i]["id"] for i in stratify_indices(items, 24, seed=42)]
    c = [items[i]["id"] for i in stratify_indices(items, 24, seed=7)]
    assert a == b and a != c and len(a) == len(c) == 24
    assert _counts(items, stratify_indices(items, 24, seed=42)) == _counts(items, stratify_indices(items, 24, seed=7))


@pytest.mark.parametrize("n", [1, 3, 5, 7, 10, 24, 30, 48])
def test_sampling_matches_retrieval_bench(n):
    """**核心契约**：唯一实现在 bench 的 stratified_sample，eval 必须逐题同批（默认 seed 也一致）。"""
    from scripts.retrieval_bench import stratified_sample

    items = _items()
    bench = [r["id"] for r in stratified_sample(items, n)]
    assert [items[i]["id"] for i in stratify_indices(items, n)] == bench, f"n={n} 与 bench 不同批"


def test_coverage_line_and_limit_old_semantics():
    """覆盖行要列出各类别与 counts 并标出未覆盖；`--limit` 仍是 items[:N]，不许改成分层。"""
    items = _items()
    line = format_coverage(items, stratify_indices(items, 24))
    assert all(cat in line for cat in ("single", "multi", "refuse", "adversarial", "cross"))
    assert "5/5" in line and "cross 2/8" in line
    gap = format_coverage([{"id": "a", "category": "x"}, {"id": "b", "category": "y"}], [0])
    assert "未覆盖" in gap and "y" in gap
    assert {_cat(it) for it in items[:5]} == {"single"} and stratify_indices(items, 5) != list(range(5))


# ------------------------------------------------------------ 脚本接线（仅 2 条 CLI）


def _run(script: Path, *args: str):
    return subprocess.run([sys.executable, str(script), *args], cwd=ROOT, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=600, env=ENV)


def test_run_eval_limit_and_stratified_are_mutually_exclusive(tmp_path):
    """两个参数语义不同，同时给必须报错退出码 2（纯参数校验，最快、无需索引）。"""
    r = _run(RUN_EVAL, "--limit", "5", "--stratified", "10", "--mode", "fake", "--out", str(tmp_path / "e.json"))
    assert r.returncode == 2, r.stdout + r.stderr
    assert "--limit" in r.stdout and "--stratified" in r.stdout


def test_run_eval_stratified_end_to_end(tmp_path, index_ready):
    """端到端：--stratified 10 真的覆盖 5 类、没退化成 items[:N]；对照脚本复用同一实现。无索引自动 skip。"""
    out = tmp_path / "eval.json"
    r = _run(RUN_EVAL, "--stratified", "10", "--mode", "fake", "--out", str(out))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "分层抽样" in r.stdout
    data = json.loads(out.read_text(encoding="utf-8"))
    assert len({row["category"] for row in data["rows"]}) >= 5
    sampling = data["summary"]["sampling"]
    assert (sampling["how"], sampling["seed"], sampling["n"]) == ("stratified", 42, 10)
    src = COMPARE_MODES.read_text(encoding="utf-8")
    assert "from scripts.run_eval import" in src and "stratify_indices" in src
    assert "def stratify_indices" not in src  # 不许自带第二套实现


def test_compare_modes_stratified_shares_sampling(tmp_path, index_ready):
    """对照脚本与 run_eval 必须**跑同一批题**，而不只是「调同一个函数」。

    覆盖率对账发现的真缺口（2026-11-16 测试合并期间丢失，原在旧文件里）：
    上一条用例只做静态断言（源码里 `from scripts.run_eval import` 且有
    `stratify_indices`、没有自带第二套实现），挡不住「跑起来两种模式抽到不同题」
    —— 那种失效不报错，只会让报告里并排比较的两列数据来自不同题目。
    """
    out = tmp_path / "cmp.json"
    r = _run(COMPARE_MODES, "--stratified", "10", "--mode", "fake", "--out", str(out))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "分层抽样" in r.stdout
    data = json.loads(out.read_text(encoding="utf-8"))
    assert (data["sampling"]["how"], data["sampling"]["n"]) == ("stratified", 10)
    assert data["sampling"]["ids"] == [row["id"] for row in data["pipeline"]["rows"]]
    assert data["sampling"]["ids"] == [row["id"] for row in data["loop"]["rows"]]
    md = out.with_suffix(".md").read_text(encoding="utf-8")
    assert "抽样口径" in md and "覆盖情况" in md


def test_compare_modes_limit_keeps_old_semantics(tmp_path, index_ready):
    """`--limit` 旧语义不能回归：按原顺序截断，且不产生 `sampling` 段。

    两个参数语义不同（截断 vs 分层），旧行为若被顺手统一，历史跑批不可复现。
    """
    out = tmp_path / "cmp.json"
    r = _run(COMPARE_MODES, "--limit", "3", "--mode", "fake", "--out", str(out))
    assert r.returncode == 0, r.stdout + r.stderr
    data = json.loads(out.read_text(encoding="utf-8"))
    assert len(data["loop"]["rows"]) == 3
    assert "sampling" not in data


# ------------------------------------------------- 静默失效自检（跑批后必查）


def _sum(**kw) -> dict:
    return {"n": 5, "must_not_hits": 0, "must_not_kind": "text", "completion_rate": 0.8,
            "citation_recall": 0.45, "errors": 0, **kw}


def _rows(cites=("a",), kp=0.5) -> list[dict]:
    return [{"id": f"x{i}", "citations": list(cites), "key_point_rate": kp} for i in range(5)]


def test_silent_selfcheck_warns_on_zero_must_not_for_real_model(capsys):
    """真实模型下 must_not_hits=0 必须告警：本项目三次踩到「指标看起来对、实际没测到」。"""
    _warn_silent_failures(_sum(), _rows(), "auto")
    out = capsys.readouterr().out
    assert "must_not_hits=0" in out and "高度可疑" in out


def test_silent_selfcheck_quiet_on_fake_healthy_and_flags_other_shapes(capsys):
    """fake 模式 must_not=0 正常、健康数据不刷警告；引用全空 / 双 1.0 则必须报出来。"""
    _warn_silent_failures(_sum(), _rows(), "fake")
    assert "fake 模式" in capsys.readouterr().out
    _warn_silent_failures(_sum(must_not_hits=3), _rows(("《民法典》#第577条",)), "auto")
    out = capsys.readouterr().out
    assert "未发现可疑形态" in out and "高度" not in out
    _warn_silent_failures(_sum(must_not_hits=3, citation_recall=0.0), _rows(()), "auto")
    assert "citations 为空" in capsys.readouterr().out
    _warn_silent_failures(_sum(must_not_hits=2, completion_rate=1.0, citation_recall=1.0), _rows(), "auto")
    assert "同时为 1.0" in capsys.readouterr().out


# ------------------------------------------------- 检索降级门控（逐题统计）


def _rows_with_health(n: int, n_degraded: int) -> list[dict]:
    """构造逐题 health 行：前 n_degraded 题降级。"""
    bad = {"degraded": True, "vector_reason": "search_failed: ConnectError"}
    good = {"degraded": False, "vector_reason": None}
    return [{"id": f"T{i:02d}", "retrieval_health": bad if i < n_degraded else good} for i in range(n)]


@pytest.mark.parametrize(("n", "n_bad", "verdict"), [(24, 0, "clean"), (24, 2, "partial"),
                                                       (10, 1, "partial"), (24, 3, "blocked")])
def test_degrade_verdicts_and_degraded_ids(n, n_bad, verdict):
    """0 降级=clean；0<ratio≤10%=partial（含恰好 10%）；>10%=blocked（必须终止，不许进全量）。"""
    c = _classify_degrade(_rows_with_health(n, n_bad))
    assert (c["verdict"], c["n_degraded_items"]) == (verdict, n_bad)
    assert c["degraded_ratio"] == round(n_bad / n, 4)
    assert c["degraded_ids"] == [f"T{i:02d}" for i in range(n_bad)]


def test_degrade_banner_shows_verdict_and_both_snapshot_groups():
    """报告顶部必须同时贴「当前原因」与「历史错误」，只贴一组会误读；无统计时不造空表。"""
    snap = {"vector_active": True, "rerank_active": True, "rerank_reason": None,
            "vector_last_error": "search_failed @ 10:00:00", "rerank_last_error": None}
    cls = {**_classify_degrade(_rows_with_health(24, 3)),
           "snapshot_begin": {**snap, "degraded": False, "vector_reason": None},
           "snapshot_end": {**snap, "degraded": True, "vector_reason": "search_failed: ConnectError"}}
    md = "\n".join(_degrade_banner({"retrieval_degrade": cls}))
    assert "n_degraded_items = 3 / 24" in md
    assert "vector_last_error" in md and "vector_reason" in md and "不可用" in md
    assert _degrade_banner({}) == []


# ------------------------------------- meta_speech 口径（门控话术不算泄漏）


def test_meta_speech_excludes_gate_text_but_catches_real_leak():
    """系统降级文案不是模型泄漏（否则越诚实上报指标越差）；真实泄漏仍要抓；全无 passed 置 None。"""
    rows = [{"id": k, "status": s, "meta_speech": m} for k, s, m in
            (("A", "passed", False), ("B", "passed", False),
             ("C", "degraded", True), ("D", "degraded", True))]
    summary = {"meta_speech_rate": 0.5}
    _recount_meta_speech(summary, rows)
    assert summary["meta_speech_rate"] == 0.0 and summary["meta_speech_rate_raw"] == 0.5
    assert "2 题系统降级文案" in summary["meta_speech_scope"]
    s2 = {"meta_speech_rate": 0.25}
    _recount_meta_speech(s2, [{"id": k, "status": "passed", "meta_speech": k == "A"} for k in "ABCD"])
    assert s2["meta_speech_rate"] == 0.25 and s2["meta_speech_ids"] == ["A"]
    s3 = {"meta_speech_rate": 1.0}
    _recount_meta_speech(s3, [{"id": f"X{i}", "status": "degraded", "meta_speech": True} for i in range(5)])
    assert s3["meta_speech_rate"] is None and "不适用" in s3["meta_speech_note"]


# ---------------------------------------- 三层质量判据（passed ≠ 答对）


def test_quality_tiers_separate_passed_from_correct():
    """passed 只等于「走出验收闸门」，必须再拆成「找对法条」与「依据引全」，说明随 summary 落盘。"""
    rows = [
        _row("A", gold=["g1", "g2"], cites=["g1", "g2"], kp=0.8),     # passed 且引全
        _row("B", gold=["g1", "g2"], cites=["g1", "x"], kp=0.25),     # passed 只命中 1/2
        _row("C", gold=["g1", "g2"], cites=["z"], kp=0.0),            # passed 但零交集
        _row("D", gold=["g1"], cites=[], kp=0.0, status="degraded"),  # 非 passed
    ]
    summary = {"completion_rate": 0.75}
    _add_quality_tiers(summary, rows)
    assert (summary["gold_hit_rate"], summary["gold_cover_rate"]) == (0.5, 0.25)
    assert summary["gold_covered_ids"] == ["A"] and summary["gold_missed_ids"] == ["B", "C"]
    assert summary["gold_cover_rate_in_passed"] == round(1 / 3, 4)
    assert summary["key_point_rate_in_passed"] == round((0.8 + 0.25 + 0.0) / 3, 4)
    assert "不等于答案正确" in summary["tier_note"] and "gold_cover_rate" in summary["tier_note"]
    empty: dict = {}
    _add_quality_tiers(empty, [])
    assert empty == {}


# --------------------------------------- 失败归因（网络故障≠编排缺陷）


def test_fail_attribution_splits_network_from_orchestration(tmp_path):
    """网络故障必须与编排缺陷分开（8 道 idle_loop 里 6 道真因是 SSL EOF），否则会改错地方。"""
    net = "模型调用失败: ConnectError: [SSL: UNEXPECTED_EOF_WHILE_READING]"
    js = "JSON 解析失败: Expecting ',' delimiter: line 2 column 1"
    lines = [json.dumps({"session": s, "event": "decision", "valid": False, "error": e},
                        ensure_ascii=False)
             for _ in range(3) for s, e in (("s_net", net), ("s_json", js))]
    (tmp_path / "traces.eval.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    rows = [{"id": "A", "status": "degraded", "checks": ["gate:idle_loop"]},
            {"id": "B", "status": "degraded", "checks": ["gate:idle_loop"]}]
    summary: dict = {}
    _attribute_failures(summary, rows, trace_dir=tmp_path)
    fa = summary["fail_attribution"]
    assert fa["infra_failure_ids"] == ["A"] and fa["model_or_orchestration_ids"] == ["B"]
    assert fa["per_item"]["A"] == {"net_errors": 3, "json_errors": 0}
    assert "trace_order_match" in fa["method"]
    safe: dict = {}
    _attribute_failures(safe, [rows[0], {"id": "B", "status": "passed", "checks": []}],
                        trace_dir=tmp_path / "nope")  # 无 trace：不崩、不把失败全判成编排缺陷
    assert safe["fail_attribution"]["n_failed"] == 1 and safe["fail_attribution"]["infra_failure_ids"] == []


# ------------------------- 可比子集（multi 只跑首轮的历史数据要单独标注）


def test_comparable_subset_legacy_aligned_and_empty():
    """历史数据（multi 只跑首轮）单独成组；已对齐时 multi 计入可比组，说明不得再称不可比。"""
    items = [{"id": "S1", "turns": []}, {"id": "S2", "turns": []}, {"id": "M1", "turns": ["问1", "问2"]}]
    rows = [_row("S1", gold=["g1"], cites=["g1"], kp=0.8),
            _row("S2", gold=["g1"], cites=[], kp=0.0, status="degraded"),
            _row("M1", gold=["g1", "g2"], cites=["g1"], kp=0.0)]
    legacy = {"multiturn_alignment": "legacy_mismatch"}
    _add_comparable_subset(legacy, rows, items)
    cs = legacy["comparable_subset"]
    assert (cs["comparable"]["n"], cs["multi_turn_mismatch"]["n"]) == (2, 1)
    aligned: dict = {}
    _add_comparable_subset(aligned, [rows[0], _row("M1", gold=["g1", "g2"], cites=["g1", "g2"], kp=0.9)],
                           [items[0], items[2]])
    cs2 = aligned["comparable_subset"]
    assert (cs2["comparable"]["n"], cs2["multi_turn_mismatch"]["n"]) == (2, 0)
    assert cs2["comparable"]["gold_cover_rate"] == 1.0
    assert "逐轮执行" in cs2["note"] or "已对齐" in cs2["note"]
    empty: dict = {}
    _add_comparable_subset(empty, [], [])
    assert empty == {}


# -------------------------- over_cite 多口径（累计 / 末轮 / 超出 gold）


def test_over_cite_scopes_edges_excess_and_refuse():
    """累计与末轮口径必须并列；畸形 refs 不崩；「多引但引全」不算罗列；拒答题多引不算 over_cite。"""
    summary: dict = {}
    _add_over_cite_by_turn(summary, [
        _row("A", cites=["c1", "c2", "c3", "c4", "c5"], checks=["refs:5"]),   # 两口径都超标
        _row("B", cites=["c1", "c2", "c3", "c4", "c5"], checks=["refs:2"]),   # 只累计超标
        _row("C", cites=["c1", "c2", "c3"], checks=["refs:3"]),               # 都不超标
    ], max_refs=6)
    assert (summary["over_cite_rate"], summary["over_cite_rate_last_turn"]) == (round(2 / 3, 4), round(1 / 3, 4))
    assert summary["max_refs"] == 6 and "末轮 refs" in summary["over_cite_note"]
    s2: dict = {}
    _add_over_cite_by_turn(s2, [_row("A", cites=["c1", "c2", "c3", "c4"], checks=["refs:abc"])], max_refs=6)
    assert (s2["over_cite_rate"], s2["over_cite_rate_last_turn"]) == (1.0, 0.0)  # 无/畸形 refs 不崩
    s3: dict = {}
    _add_over_cite_by_turn(s3, [
        _row("OK", gold=["g1"], cites=["g1", "x", "y", "z"]),                    # 多引但引全
        _row("BAD", gold=["g1", "g2"], cites=["g1", "x", "y", "z", "w", "v"]),  # 多引且没引全
    ], max_refs=6)
    assert s3["over_cite_excess_ids"] == ["BAD"] and s3["over_cite_covered_ids"] == ["OK"]
    s4: dict = {}
    _add_over_cite_by_turn(s4, [_row("R", gold=[], cites=["a", "b", "c", "d"], answerable=False)], max_refs=6)
    assert s4["over_cite_excess_ids"] == []


# ---------------------------- 配对对比（消除 n_passed 变化的分母陷阱）


def test_paired_delta_only_compares_both_passed(tmp_path):
    """只统计两次都 passed 的题：分母固定，差值才是同批题的真实变化；基线缺失只记 error。"""
    spec = [("A", 0.5, 0.75, 5000, 8000), ("B", 0.0, 0.25, 6000, 7000), ("C", 0.0, 0.5, 9000, 9500)]
    prev = tmp_path / "prev.json"
    prev.write_text(json.dumps({"rows": [
        {"id": i, "status": "degraded" if i == "C" else "passed", "key_point_rate": b, "tokens": t0}
        for i, b, _a, t0, _t1 in spec]}), encoding="utf-8")
    rows = [{"id": i, "status": "passed", "key_point_rate": a, "tokens": t1} for i, _b, a, _t0, t1 in spec]
    summary: dict = {}
    _add_paired_delta(summary, rows, str(prev))
    kp = summary["paired_delta"]["key_point_rate"]
    assert (kp["n"], kp["ids"]) == (2, ["A", "B"])   # C 在基线里不是 passed，必须排除
    assert (kp["mean_before"], kp["mean_after"], kp["mean_delta"]) == (0.25, 0.5, 0.25)
    assert summary["paired_delta"]["tokens"]["mean_delta"] == 2000.0
    missing: dict = {}
    _add_paired_delta(missing, rows, str(tmp_path / "nope.json"))
    assert "error" in missing["paired_delta"]


# ------------------------ overall_ok 双口径（待人工核题会被计为失败）


def test_overall_ok_ex_review_reports_both_scopes():
    """待人工核（refusal_ok=None）会被 bool(None) 计为失败，两个口径必须并列；全待核不除零。"""
    rows = [{"id": k, "answerable": k != "REVIEW", "ok": k.startswith("OK"), "refusal_ok": None}
            for k in ("OK1", "OK2", "FAIL", "REVIEW")]
    summary = {"overall_ok_rate": 0.5}
    _add_overall_ok_ex_review(summary, rows)
    assert summary["overall_ok_rate_incl_review"] == 0.5
    assert summary["refusal_needs_review_ids"] == ["REVIEW"]
    assert summary["overall_ok_rate_ex_review"] == round(2 / 3, 4)
    assert "待人工核" in summary["overall_ok_note"]
    all_review = {"overall_ok_rate": 0.0}
    _add_overall_ok_ex_review(all_review, [{"id": f"R{i}", "answerable": False, "ok": False,
                                           "refusal_ok": None} for i in range(3)])
    assert (all_review["overall_ok_rate_ex_review"], all_review["n_refusal_needs_review"]) == (None, 3)


class TestTwoDimensionalStratification:
    """二维分层（category × level）· 2026-11-23 新增。

    为什么需要：只按题型分层时，类内难度分布可能偏离全集（例如 30 题里 L3 占 53%、
    L1 只有 1 题），而难度是「答案完整度」最直接的解释变量。二维分层在类内再按
    level 配额，保证难度覆盖；默认 dims=("category",) 时行为与历史逐位一致。
    """

    def _rows(self):
        import json
        from pathlib import Path

        p = Path(__file__).resolve().parent.parent / "data/eval/case_testset_v1.jsonl"
        return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]

    def test_two_dim_covers_all_levels(self):
        from scripts.retrieval_bench import stratified_sample
        from collections import Counter

        rows = self._rows()
        picked = stratified_sample(rows, 30, seed=20261123, dims=("category", "level"))
        assert len(picked) == 30
        lv = Counter(r["level"] for r in picked)
        assert set(lv) == {"L1", "L2", "L3", "L4"}, f"难度层缺失: {lv}"
        # 每个难度层的占比与全集的偏差不超过 10 个百分点
        total = Counter(r["level"] for r in rows)
        for k, v in total.items():
            full_share = v / len(rows)
            sample_share = lv.get(k, 0) / len(picked)
            assert abs(sample_share - full_share) <= 0.10, f"{k} 偏差过大: {sample_share:.2f} vs {full_share:.2f}"

    def test_two_dim_reproducible(self):
        from scripts.retrieval_bench import stratified_sample

        rows = self._rows()
        a = [r["id"] for r in stratified_sample(rows, 30, seed=7, dims=("category", "level"))]
        b = [r["id"] for r in stratified_sample(rows, 30, seed=7, dims=("category", "level"))]
        c = [r["id"] for r in stratified_sample(rows, 30, seed=8, dims=("category", "level"))]
        assert a == b, "同 seed 必须逐题一致（可复现）"
        assert a != c, "不同 seed 应给出不同样本"

    def test_default_dims_unchanged(self):
        """dims 缺省与显式 category 必须逐题一致——历史跑批可复现的前提。"""
        from scripts.retrieval_bench import stratified_sample

        rows = self._rows()
        default = [r["id"] for r in stratified_sample(rows, 24, seed=42)]
        explicit = [r["id"] for r in stratified_sample(rows, 24, seed=42, dims=("category",))]
        assert default == explicit

    def test_two_dim_exact_n_all_tiers(self):
        """二维分层在任意 n 下必须返回恰好 n 题（回归守卫）。

        实测缺陷（2026-11-23）：类内「每层保底 1」在层数 > 类配额时会超量——
        n=10/12 时返回 14 题。修法：层数超过配额时按层大小降序取前 k 层各 1 题。
        """
        from scripts.retrieval_bench import stratified_sample

        rows = self._rows()
        for n in (8, 10, 12, 20, 24, 30, 48, 60):
            picked = stratified_sample(rows, n, seed=20261123, dims=("category", "level"))
            assert len(picked) == n, f"n={n} 返回了 {len(picked)} 题"
