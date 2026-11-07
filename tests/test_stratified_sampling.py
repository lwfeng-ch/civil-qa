"""分层抽样的契约。

为什么必须守住这几条
------------------
评测集 `data/eval/case_testset_v1.jsonl` 是**按 category 顺序排列**的：

    Counter({'single': 48, 'multi': 20, 'refuse': 12, 'adversarial': 12, 'cross': 8})

于是 `--limit 24` 实际只跑前 24 题，**全是 single**。而代码里 `--limit` 就是
`items[:N]`，看起来人畜无害，实测却让「先跑 24 题验证链路」变成了
「只验证最简的一层」。这类坑不报错、只让结论失去代表性，是最难发现的一类。

本文件守三件事：
1. **配额按比例**：24 题时 single/multi 的占比要对得上题集占比；
2. **每类至少 2 题**：cross 只有 8/100，纯比例在 n=24 时只分到 1 题，
   1 题不足以说明该层好坏，必须保底 2 题；
3. **同种子可复现**：两次 `--stratified 24` 必须是同一批题，
   否则「对照实验」的两组数据其实不可比。
"""
from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.run_eval import (  # noqa: E402
    _MIN_PER_CATEGORY,
    _add_comparable_subset,
    _add_over_cite_by_turn,
    _add_overall_ok_ex_review,
    _add_paired_delta,
    _add_quality_tiers,
    _attribute_failures,
    _classify_degrade,
    _degrade_banner,
    _recount_meta_speech,
    _warn_silent_failures,
    format_coverage,
    stratify_indices,
)

TESTSET = ROOT / "data" / "eval" / "case_testset_v1.jsonl"
RUN_EVAL = ROOT / "scripts" / "run_eval.py"
COMPARE_MODES = ROOT / "scripts" / "compare_modes.py"


def _items() -> list[dict]:
    return [json.loads(line) for line in TESTSET.read_text(encoding="utf-8").splitlines() if line.strip()]


def _counts(items: list[dict], picked: list[int]) -> Counter:
    return Counter(str(items[i].get("category") or "unknown") for i in picked)


# ---------------------------------------------------------------- 配额分配


def test_stratified_24_covers_every_category():
    """24 题必须覆盖全部 5 个类别——这正是 --limit 24 做不到的事。"""
    items = _items()
    counts = _counts(items, stratify_indices(items, 24))
    total = Counter(str(it.get("category") or "unknown") for it in items)
    assert set(counts) == set(total), f"漏掉了类别：{set(total) - set(counts)}"


def test_stratified_quota_follows_category_proportion():
    """配额大体按题集占比走：48/100 的 single 应拿到接近一半的配额。"""
    items = _items()
    total = Counter(str(it.get("category") or "unknown") for it in items)
    counts = _counts(items, stratify_indices(items, 24))
    for cat, n_total in total.items():
        ideal = 24 * n_total / len(items)
        # 允许 ±1 的取整误差（保底也会从大类挪走 1 题）
        assert abs(counts[cat] - ideal) <= 1.1, f"{cat} 配额 {counts[cat]} 偏离理想 {ideal:.2f}"


def test_stratified_returns_exactly_n_sorted():
    """返回正好 n 题，且按原顺序排列（报告顺序要与题集一致）。"""
    items = _items()
    for n in (5, 10, 24, 48):
        picked = stratify_indices(items, n)
        assert len(picked) == n, f"n={n} 返回了 {len(picked)} 题"
        assert picked == sorted(picked), f"n={n} 的下标没有按原顺序"
        assert len(set(picked)) == n, f"n={n} 出现重复题"


def test_cap_requests_more_than_available_returns_all():
    """n 超过题数时不重复补题，直接返回全部。"""
    items = _items()
    picked = stratify_indices(items, len(items) + 50)
    assert picked == list(range(len(items)))


def test_zero_and_empty_inputs():
    items = _items()
    assert stratify_indices(items, 0) == []
    assert stratify_indices([], 10) == []


# ---------------------------------------------------------- 每类至少 2 题


def test_each_category_gets_at_least_two():
    """5 类 × 至少 2 题：n=10 时正好每类 2 题。"""
    items = _items()
    counts = _counts(items, stratify_indices(items, 10))
    for cat, n in counts.items():
        assert n >= _MIN_PER_CATEGORY, f"{cat} 只有 {n} 题，低于保底 {_MIN_PER_CATEGORY}"


def test_small_category_not_starved_at_24():
    """cross=8/100，纯比例在 24 题里只能分到 1 题；保底必须把它拉到 2 题。"""
    items = _items()
    counts = _counts(items, stratify_indices(items, 24))
    assert counts["cross"] >= _MIN_PER_CATEGORY
    # refuse / adversarial 各有 12 题，同样小，也都不能被压到 1 题
    assert counts["refuse"] >= _MIN_PER_CATEGORY
    assert counts["adversarial"] >= _MIN_PER_CATEGORY


def test_tiny_n_gives_up_min_per_category_but_still_returns_n():
    """n 小到保底都放不下（5 类×2=10 > n=7）时放弃保底，但仍必须正好返回 7 题。

    宁可牺牲保底，也不能超额返回——否则 `--stratified 7` 会跑出 10 题，
    报告里的 n 和实际跑的对不上。
    """
    items = _items()
    picked = stratify_indices(items, 7)
    assert len(picked) == 7
    assert len(set(picked)) == 7


def test_category_smaller_than_min_is_capped():
    """某类本身不足保底题数时，最多取尽该类，不重复取题。"""
    items = [
        {"id": "a", "category": "big"},
        {"id": "b", "category": "big"},
        {"id": "c", "category": "big"},
        {"id": "d", "category": "solo"},
    ]
    picked = stratify_indices(items, 3)
    counts = _counts(items, picked)
    assert len(picked) == 3
    assert counts["solo"] <= 1


# ------------------------------------------------------------ 可复现性


def test_same_seed_is_reproducible():
    """同种子两次抽样必须是同一批题（用 id 比对，不只看下标）。"""
    items = _items()
    a = [items[i]["id"] for i in stratify_indices(items, 24)]
    b = [items[i]["id"] for i in stratify_indices(items, 24)]
    assert a == b


def test_different_seed_picks_different_set():
    """换种子必须换题，否则 seed 参数是假的。"""
    items = _items()
    a = [items[i]["id"] for i in stratify_indices(items, 24, seed=42)]
    b = [items[i]["id"] for i in stratify_indices(items, 24, seed=7)]
    assert a != b
    # 配额不随种子变：换种子换的是「哪几题」，不是「每类几题」
    assert len(a) == len(b) == 24


def test_seed_does_not_shift_category_quota():
    a = _counts(_items(), stratify_indices(_items(), 24, seed=42))
    b = _counts(_items(), stratify_indices(_items(), 24, seed=7))
    assert a == b


def test_sampling_matches_retrieval_bench():
    """**核心契约**：eval 的抽样必须与检索快评 bench 抽到同一批题。

    这条防的是「两套口径」：bench 报 recall@10=0.6058 的 30 题，
    与 run_eval 报 citation_recall 的 30 题若不是同一批，
    两个数字就没法互相解释。项目历史上已经因为两套不兼容口径
    吃过一次亏（`app/judge.py` 注释里 must_not 恒为 0 的案例）。

    实现上就是直接 import `scripts.retrieval_bench.stratified_sample`，
    本测试把「同一 seed、同一 n → 同一批 id」这个性质钉死。
    """
    from scripts.retrieval_bench import stratified_sample

    items = _items()
    for n in (10, 24, 30, 48):
        bench_ids = [r["id"] for r in stratified_sample(items, n, 42)]
        eval_ids = [items[i]["id"] for i in stratify_indices(items, n, seed=42)]
        assert bench_ids == eval_ids, f"n={n} 时 bench 与 eval 抽到的不是同一批题"


def test_default_seed_matches_bench_default():
    """默认 seed 必须与 bench 的默认（42）一致，否则不显式传 seed 时会错位。"""
    from scripts.retrieval_bench import stratified_sample

    items = _items()
    assert [r["id"] for r in stratified_sample(items, 24)] == [
        items[i]["id"] for i in stratify_indices(items, 24)
    ]


def test_all_n_converge_and_align_with_bench():
    """n < 类数×2 时也必须收敛，且与 bench 逐题一致。

    背景：bench 的配额扣减循环早期只在 `quota > 2` 时生效，5 类全部降到 2 后
    外层 while 永不收敛，`--stratified 7` 直接挂死（实测复现，比报错更难排查）。
    lead 已修（`min_each=1` + `progressed` 兜底）。

    这里同时钉死两件事：
    1. 全档都能返回正好 n 题（不死循环）；
    2. **每一档都与 bench 抽到同一批题**——我此前为此写了本地兜底，
       结果反而在 n=3/5/7/9 制造了第二套口径（eval≠bench），已删掉兜底。
       两套实现漂移正是本项目的历史坑，不能再犯。
    """
    from scripts.retrieval_bench import stratified_sample

    items = _items()
    for n in (1, 3, 5, 7, 8, 9):
        picked = stratify_indices(items, n)
        assert len(picked) == n, f"n={n} 返回了 {len(picked)} 题（死循环或超额返回）"
        assert len(set(picked)) == n
        bench_ids = [r["id"] for r in stratified_sample(items, n, 42)]
        assert [items[i]["id"] for i in picked] == bench_ids, f"n={n} 时与 bench 抽到不同题"


def test_min_per_category_three_supported():
    """task-3 的验收口径写的是「每类至少 3 题」，与指令的「至少 2 题」不同。

    实现默认 2（与 bench 对齐），但允许调用方提高到 3，且提高后仍然正好 n 题。
    """
    items = _items()
    picked = stratify_indices(items, 24, min_per_category=3)
    counts = _counts(items, picked)
    assert len(picked) == 24
    for cat, k in counts.items():
        assert k >= 3, f"{cat} 只有 {k} 题，低于要求的 3"


# ------------------------------------------------------------- 覆盖说明


def test_coverage_line_reports_every_category_and_count():
    """报告必须写清「覆盖了哪些 category、各几题」。"""
    items = _items()
    picked = stratify_indices(items, 24)
    line = format_coverage(items, picked)
    for cat in ("single", "multi", "refuse", "adversarial", "cross"):
        assert cat in line
    assert "5/5" in line
    # 形如 "cross 2/8"，读报告的人要能直接看出抽样强度
    assert "cross 2/8" in line


def test_coverage_line_flags_uncovered_category():
    items = [
        {"id": "a", "category": "x"},
        {"id": "b", "category": "y"},
    ]
    line = format_coverage(items, [0])
    assert "未覆盖" in line and "y" in line


# --------------------------------------------------------- 脚本接线（CLI）


def _run(script: Path, *args: str, tmp_path: Path):
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
        env={
            **__import__("os").environ,
            "CIVIL_QA_OFFLINE": "1",
            "CIVIL_QA_OBS": "0",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
        },
    )


def test_run_eval_stratified_cli_end_to_end(tmp_path):
    """端到端：--stratified 真的按分层抽题，而不是退化成 items[:N]。"""
    out = tmp_path / "eval.json"
    r = _run(RUN_EVAL, "--stratified", "10", "--mode", "fake", "--out", str(out), tmp_path=tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    # 日志里必须打印覆盖情况
    assert "分层抽样" in r.stdout
    data = json.loads(out.read_text(encoding="utf-8"))
    cats = Counter(row["category"] for row in data["rows"])
    # 关键回归：10 题里若全是 single，说明分层没生效（就是 --limit 的老问题）
    assert len(cats) >= 5, f"只覆盖了 {dict(cats)}"
    assert data["summary"]["sampling"]["how"] == "stratified"
    assert data["summary"]["sampling"]["seed"] == 42
    assert data["summary"]["sampling"]["n"] == 10


def test_run_eval_limit_and_stratified_are_mutually_exclusive(tmp_path):
    """两个参数语义不同，同时给必须报错，不能一个静默覆盖另一个。"""
    out = tmp_path / "eval.json"
    r = _run(RUN_EVAL, "--limit", "5", "--stratified", "10", "--mode", "fake", "--out", str(out),
             tmp_path=tmp_path)
    assert r.returncode == 2
    assert "--limit" in r.stdout and "--stratified" in r.stdout


def test_run_eval_limit_keeps_old_semantics(tmp_path):
    """--limit 保持原语义（按原顺序截断），不能被改成分层——那是破坏性变更。"""
    out = tmp_path / "eval.json"
    r = _run(RUN_EVAL, "--limit", "5", "--mode", "fake", "--out", str(out), tmp_path=tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    data = json.loads(out.read_text(encoding="utf-8"))
    assert len(data["rows"]) == 5
    # 前 5 题都是 single：这是既有事实，也正是需要 --stratified 的原因
    assert {row["category"] for row in data["rows"]} == {"single"}
    assert "sampling" not in data["summary"]


def test_compare_modes_stratified_shares_sampling(tmp_path):
    """对照脚本必须与 run_eval 用同一份分层实现，且两种模式跑同一批题。

    守卫说明：干净克隆里没有索引（`data/index/*` 被 gitignore），
    `compare_modes.py` 内部要建 Retriever，会因找不到 articles.jsonl 而非零退出。
    那不是「对照契约被破坏」，是环境缺前置——必须 skip，而不是让整条
    `git clone → pytest` 的验收线变红（这条线是写论文实验章之前必须绿的）。
    """
    import pytest

    from app.config import load_config

    if not load_config().index_path.exists():
        pytest.skip("索引未构建（data/index/* 被 gitignore），compare_modes 需要 Retriever")

    out = tmp_path / "cmp.json"
    r = _run(
        COMPARE_MODES, "--stratified", "10", "--mode", "fake", "--out", str(out),
        "--date", "2026-11-06", tmp_path=tmp_path,
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "分层抽样" in r.stdout
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["sampling"]["how"] == "stratified"
    assert data["sampling"]["n"] == 10
    assert data["sampling"]["ids"] == [row["id"] for row in data["pipeline"]["rows"]]
    assert data["sampling"]["ids"] == [row["id"] for row in data["loop"]["rows"]]
    # 报告里也要有抽样口径，否则读者不知道这 10 题的代表性
    md = out.with_suffix(".md").read_text(encoding="utf-8")
    assert "抽样口径" in md and "覆盖情况" in md
    assert "single" in md and "cross" in md


def test_compare_modes_limit_still_works(tmp_path):
    """既有 --limit 行为不能回归（旧测试也依赖它，改动必须是兼容的）。

    与上一个用例同理：无索引时 skip，不把「环境缺前置」记成「行为回归」。
    """
    import pytest

    from app.config import load_config

    if not load_config().index_path.exists():
        pytest.skip("索引未构建（data/index/* 被 gitignore），compare_modes 需要 Retriever")

    out = tmp_path / "cmp.json"
    r = _run(COMPARE_MODES, "--limit", "3", "--mode", "fake", "--out", str(out), tmp_path=tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    data = json.loads(out.read_text(encoding="utf-8"))
    assert len(data["loop"]["rows"]) == 3
    assert "sampling" not in data


# ------------------------------------------------- 静默失效自检（跑批后必查）


def test_silent_selfcheck_flags_zero_must_not_on_real_model(capsys):
    """真实模型下 must_not_hits=0 必须报警。

    这个项目已经三次踩到「指标看起来对、实际没测到」：
    must_not 恒 0、intent 恒 1.0、容差恒不生效。共同特征是**不报错**，
    所以跑批结束必须主动喊一声，而不是等人肉发现。
    """
    rows = [{"id": f"x{i}", "citations": ["a"], "key_point_rate": 0.5} for i in range(5)]
    _warn_silent_failures(
        {"n": 5, "must_not_hits": 0, "must_not_kind": "text", "completion_rate": 0.8,
         "citation_recall": 0.45, "errors": 0},
        rows, "auto",
    )
    out = capsys.readouterr().out
    assert "must_not_hits=0" in out
    assert "高度可疑" in out


def test_silent_selfcheck_quiets_fake_mode(capsys):
    """fake 模式 must_not=0 是正常的，不能制造噪音——否则警告会被无视。"""
    rows = [{"id": f"x{i}", "citations": ["a"], "key_point_rate": 0.5} for i in range(5)]
    _warn_silent_failures(
        {"n": 5, "must_not_hits": 0, "must_not_kind": "text", "completion_rate": 0.8,
         "citation_recall": 0.45, "errors": 0},
        rows, "fake",
    )
    out = capsys.readouterr().out
    assert "fake 模式" in out


def test_silent_selfcheck_flags_all_empty_citations(capsys):
    """全部引用为空 = 检索没接到题目上（题目字段读错），必须报出来。"""
    rows = [{"id": f"x{i}", "citations": [], "key_point_rate": 0.0} for i in range(5)]
    _warn_silent_failures(
        {"n": 5, "must_not_hits": 3, "must_not_kind": "text", "completion_rate": 0.8,
         "citation_recall": 0.0, "errors": 0},
        rows, "auto",
    )
    out = capsys.readouterr().out
    assert "citations 为空" in out


def test_silent_selfcheck_flags_perfect_scores(capsys):
    """completion 与 recall 同时 1.0：检查是不是根本没在打分。"""
    rows = [{"id": f"x{i}", "citations": ["a"], "key_point_rate": 1.0} for i in range(5)]
    _warn_silent_failures(
        {"n": 5, "must_not_hits": 2, "must_not_kind": "text", "completion_rate": 1.0,
         "citation_recall": 1.0, "errors": 0},
        rows, "auto",
    )
    out = capsys.readouterr().out
    assert "同时为 1.0" in out


def test_silent_selfcheck_silent_on_healthy_run(capsys):
    """健康数据不能刷警告，否则真有问题时没人看。"""
    rows = [{"id": f"x{i}", "citations": ["《民法典》#第577条"], "key_point_rate": 0.5, "ok": i % 2 == 0}
            for i in range(5)]
    _warn_silent_failures(
        {"n": 5, "must_not_hits": 3, "must_not_kind": "text", "completion_rate": 0.8,
         "citation_recall": 0.45, "errors": 0},
        rows, "auto",
    )
    out = capsys.readouterr().out
    assert "未发现可疑形态" in out
    assert "可疑" in out and "高度" not in out


# ------------------------------------------- 检索降级门控（逐题统计）


def _rows_with_health(n: int, n_degraded: int) -> list[dict]:
    """构造逐题 health 行：前 n_degraded 题降级。"""
    rows = []
    for i in range(n):
        h = {"degraded": True, "vector_reason": "search_failed: ConnectError"} if i < n_degraded \
            else {"degraded": False, "vector_reason": None}
        rows.append({"id": f"T{i:02d}", "retrieval_health": h})
    return rows


def test_degrade_clean_when_no_item_degraded():
    """0 降级题 → clean，数据可用于论文结论。"""
    c = _classify_degrade(_rows_with_health(24, 0))
    assert c["verdict"] == "clean"
    assert c["n_degraded_items"] == 0
    assert c["degraded_ids"] == []


def test_degrade_partial_within_ten_percent():
    """0 < ratio ≤ 10% → partial：可用但必须标注。

    24 题时 10% = 2.4 题，所以 2 题降级仍属 partial（不能因为「只有两道」就忽略）。
    """
    c = _classify_degrade(_rows_with_health(24, 2))
    assert c["verdict"] == "partial"
    assert c["n_degraded_items"] == 2
    assert c["degraded_ratio"] == round(2 / 24, 4)


def test_degrade_blocked_above_ten_percent():
    """ratio > 10% → blocked：必须终止，不许进全量（否则白烧 232 万 token）。"""
    c = _classify_degrade(_rows_with_health(24, 3))  # 12.5%
    assert c["verdict"] == "blocked"
    assert c["n_degraded_items"] == 3
    # 边界：恰好 10% 不算 blocked
    c2 = _classify_degrade(_rows_with_health(10, 1))  # 10.0%
    assert c2["verdict"] == "partial"


def test_degrade_reports_ids_for_troubleshooting():
    """必须给出降级题 id，否则无法定位是哪几题、要不要重跑。"""
    c = _classify_degrade(_rows_with_health(24, 3))
    assert c["degraded_ids"] == ["T00", "T01", "T02"]


def test_degrade_banner_shows_verdict_and_both_snapshot_groups():
    """报告顶部必须同时贴「当前原因」与「历史错误」两组字段。

    修掉 vector_reason 粘滞后 health 有两组字段：`*_reason`（当前，参与判定）
    与 `*_last_error`（历史，仅供排障）。只贴一组会误读。
    """
    summary = {
        "retrieval_degrade": {
            **_classify_degrade(_rows_with_health(24, 3)),
            "snapshot_begin": {"degraded": False, "vector_active": True, "rerank_active": True,
                               "vector_reason": None, "rerank_reason": None,
                               "vector_last_error": "search_failed @ 10:00:00", "rerank_last_error": None},
            "snapshot_end": {"degraded": True, "vector_active": False, "rerank_active": True,
                             "vector_reason": "search_failed: ConnectError", "rerank_reason": None,
                             "vector_last_error": "search_failed @ 10:00:00", "rerank_last_error": None},
        }
    }
    md = "\n".join(_degrade_banner(summary))
    assert "n_degraded_items = 3 / 24" in md
    assert "vector_last_error" in md      # 历史错误
    assert "vector_reason" in md          # 当前原因
    assert "不可用" in md                  # blocked 判定


def test_degrade_banner_absent_means_no_section():
    """没有降级统计时不硬造一段空表——但真实跑批一定会有这段（summary 必带）。"""
    assert _degrade_banner({}) == []


# ------------------------------------- meta_speech 口径（门控话术不算泄漏）


def test_meta_speech_excludes_system_gate_text():
    """门控降级文案不是模型泄漏内部话语，必须从 meta_speech_rate 分母里剔除。

    24 题试跑实测 meta_speech_rate=0.2083，5 条全是
    「已超动作预算 10 次」「系统在第 8 轮触发资源门控」这类**系统生成**文案。
    计入的话，「系统越诚实地上报降级，质量指标越差」——指标方向反了。
    """
    rows = [
        {"id": "A", "status": "passed", "meta_speech": False},
        {"id": "B", "status": "passed", "meta_speech": False},
        {"id": "C", "status": "degraded", "meta_speech": True},   # 门控话术，应剔除
        {"id": "D", "status": "degraded", "meta_speech": True},   # 同上
    ]
    summary = {"meta_speech_rate": 0.5}
    _recount_meta_speech(summary, rows)
    assert summary["meta_speech_rate"] == 0.0
    assert summary["meta_speech_rate_raw"] == 0.5   # 原始值必须留档
    assert "2 题系统降级文案" in summary["meta_speech_scope"]


def test_meta_speech_still_catches_model_leak_on_passed_items():
    """真的在 passed 答案里泄漏内部话语，仍然要被抓到（修正不是放水）。"""
    rows = [
        {"id": "A", "status": "passed", "meta_speech": True},   # 模型真泄漏
        {"id": "B", "status": "passed", "meta_speech": False},
        {"id": "C", "status": "passed", "meta_speech": False},
        {"id": "D", "status": "passed", "meta_speech": False},
    ]
    summary = {"meta_speech_rate": 0.25}
    _recount_meta_speech(summary, rows)
    assert summary["meta_speech_rate"] == 0.25
    assert summary["meta_speech_ids"] == ["A"]


def test_meta_speech_unavailable_when_nothing_passed():
    """全轮没有一道 passed 时该比率无意义（分母全是系统文案），置 None 而不是 0。"""
    rows = [{"id": f"X{i}", "status": "degraded", "meta_speech": True} for i in range(5)]
    summary = {"meta_speech_rate": 1.0}
    _recount_meta_speech(summary, rows)
    assert summary["meta_speech_rate"] is None
    assert summary["meta_speech_rate_raw"] == 1.0
    assert "不适用" in summary["meta_speech_note"]


# ---------------------------------------- 三层质量判据（passed ≠ 答对）


def test_quality_tiers_separate_passed_from_correct():
    """`passed` 只等于「走出验收闸门」，必须再拆成「找对法条」与「依据引全」。

    真实数据（2026-11-07 v1 24 题）：0.542 / 0.458 / 0.167。
    只报第一层会让人以为「答对了 54%」，实际只有 17% 的题把依据引全。
    """
    rows = [
        # passed 且 gold 全覆盖
        {"id": "A", "status": "passed", "gold": ["g1", "g2"], "citations": ["g1", "g2"], "key_point_rate": 0.8},
        # passed 且只命中 1/2
        {"id": "B", "status": "passed", "gold": ["g1", "g2"], "citations": ["g1", "x"], "key_point_rate": 0.25},
        # passed 但与 gold 毫无交集（真实存在的 T59 形态）
        {"id": "C", "status": "passed", "gold": ["g1", "g2"], "citations": ["z"], "key_point_rate": 0.0},
        # 非 passed
        {"id": "D", "status": "degraded", "gold": ["g1"], "citations": [], "key_point_rate": 0.0},
    ]
    summary = {"completion_rate": 0.75}
    _add_quality_tiers(summary, rows)
    assert summary["completion_rate"] == 0.75
    assert summary["gold_hit_rate"] == 0.5        # A、B 命中 ≥1
    assert summary["gold_cover_rate"] == 0.25     # 只有 A 引全
    assert summary["gold_covered_ids"] == ["A"]
    assert summary["gold_missed_ids"] == ["B", "C"]
    # passed 题内的覆盖率：3 题 passed 且有 gold，1 题引全 → 1/3
    assert summary["gold_cover_rate_in_passed"] == round(1 / 3, 4)
    assert summary["key_point_rate_in_passed"] == round((0.8 + 0.25 + 0.0) / 3, 4)


def test_quality_tiers_note_is_mandatory():
    """口径说明必须随 summary 一起落盘，否则报告里 0.542 会被单独引用。"""
    rows = [{"id": "A", "status": "passed", "gold": ["g1"], "citations": ["g1"], "key_point_rate": 0.5}]
    summary = {}
    _add_quality_tiers(summary, rows)
    assert "不等于答案正确" in summary["tier_note"]
    assert "gold_cover_rate" in summary["tier_note"]


def test_quality_tiers_empty_rows_no_crash():
    summary = {}
    _add_quality_tiers(summary, [])
    assert summary == {}


# --------------------------------------- 失败归因（网络故障≠编排缺陷）


def test_fail_attribution_splits_network_from_orchestration(tmp_path):
    """网络故障必须与编排缺陷分开，否则会「改错地方」。

    真实教训（2026-11-07 v3）：8 道 idle_loop 里 6 道真实原因是 SSL EOF（模型端点没连上），
    只有 2 道是 JSON 缺陷。只按 `row["checks"]`（只有 `gate:idle_loop`）会 8 道全判成编排问题。
    """
    trace = tmp_path / "traces.eval.jsonl"
    lines = []
    # 2 个 session：一个网络错误 ×3，一个 JSON 错误 ×3
    for _ in range(3):
        lines.append(json.dumps({"session": "s_net", "event": "decision", "valid": False,
                                 "error": "模型调用失败: ConnectError: [SSL: UNEXPECTED_EOF_WHILE_READING]"},
                                ensure_ascii=False))
        lines.append(json.dumps({"session": "s_json", "event": "decision", "valid": False,
                                 "error": "JSON 解析失败: Expecting ',' delimiter: line 2 column 1"},
                                ensure_ascii=False))
    trace.write_text("\n".join(lines) + "\n", encoding="utf-8")
    rows = [
        {"id": "A", "status": "degraded", "checks": ["gate:idle_loop"]},
        {"id": "B", "status": "degraded", "checks": ["gate:idle_loop"]},
    ]
    summary = {}
    _attribute_failures(summary, rows, trace_dir=tmp_path)
    fa = summary["fail_attribution"]
    assert fa["infra_failure_ids"] == ["A"]
    assert fa["model_or_orchestration_ids"] == ["B"]
    assert fa["per_item"]["A"] == {"net_errors": 3, "json_errors": 0}
    # 必须标出方法局限，避免被当作精确统计使用
    assert "trace_order_match" in fa["method"]


def test_fail_attribution_without_trace_falls_back_safely(tmp_path):
    """没有 trace 时不能崩，也不能把全部失败都归成编排缺陷（宁可归为未知）。"""
    rows = [
        {"id": "A", "status": "degraded", "checks": ["gate:idle_loop"]},
        {"id": "B", "status": "passed", "checks": []},
    ]
    summary = {}
    _attribute_failures(summary, rows, trace_dir=tmp_path)  # 目录里没有 trace
    fa = summary["fail_attribution"]
    assert fa["n_failed"] == 1
    assert fa["infra_failure_ids"] == []
    assert fa["model_or_orchestration_ids"] == ["A"]


def test_fail_attribution_skips_passed():
    rows = [{"id": "A", "status": "passed", "checks": []}]
    summary = {}
    _attribute_failures(summary, rows, trace_dir="nonexistent")
    assert summary["fail_attribution"]["n_failed"] == 0


# ------------------------- 可比子集（multi 题只跑首轮，标注含两轮）


def test_comparable_subset_legacy_mode_still_splits():
    """历史数据（旧取题逻辑跑出的 v1/v2/v3）仍要能拆分，否则无法正确解读那些数字。

    `app/eval.py` 已修（multi 题逐轮执行），但历史结果不可重算，
    所以保留 `legacy_mismatch` 模式供重算旧数据。
    """
    items = [
        {"id": "S1", "turns": []},
        {"id": "S2", "turns": []},
        {"id": "M1", "turns": ["问1", "问2"]},
    ]
    rows = [
        {"id": "S1", "status": "passed", "gold": ["g1"], "citations": ["g1"], "key_point_rate": 0.8},
        {"id": "S2", "status": "degraded", "gold": ["g1"], "citations": [], "key_point_rate": 0.0},
        {"id": "M1", "status": "passed", "gold": ["g1", "g2"], "citations": ["g1"], "key_point_rate": 0.0},
    ]
    summary = {"multiturn_alignment": "legacy_mismatch"}
    _add_comparable_subset(summary, rows, items)
    cs = summary["comparable_subset"]
    assert cs["comparable"]["n"] == 2
    assert cs["multi_turn_mismatch"]["n"] == 1
    assert cs["multiturn_alignment"] == "legacy_mismatch"


def test_comparable_subset_aligned_mode_includes_multi():
    """新口径下 multi 题已逐轮执行，必须计入可比组——否则会继续误报「口径不可比」。

    `app/eval.py` 修复后，`turns` 非空时逐轮执行、引用累计，
    标注（两轮合并）与所跑轮次（两轮）已对齐。
    """
    items = [
        {"id": "S1", "turns": []},
        {"id": "M1", "turns": ["问1", "问2"]},
    ]
    rows = [
        {"id": "S1", "status": "passed", "gold": ["g1"], "citations": ["g1"], "key_point_rate": 0.5},
        {"id": "M1", "status": "passed", "gold": ["g1", "g2"], "citations": ["g1", "g2"], "key_point_rate": 0.9},
    ]
    summary = {}
    _add_comparable_subset(summary, rows, items)
    cs = summary["comparable_subset"]
    assert cs["comparable"]["n"] == 2          # multi 也计入
    assert cs["multi_turn_mismatch"]["n"] == 0
    assert cs["comparable"]["gold_cover_rate"] == 1.0
    assert cs["multiturn_alignment"] == "aligned"


def test_comparable_subset_aligned_note_does_not_claim_mismatch():
    """新口径的说明不能再说「gold/kp 不可比」——那会让读者误判数据。"""
    items = [{"id": "S1", "turns": []}]
    rows = [{"id": "S1", "status": "passed", "gold": ["g1"], "citations": ["g1"], "key_point_rate": 0.5}]
    summary = {}
    _add_comparable_subset(summary, rows, items)
    note = summary["comparable_subset"]["note"]
    assert "逐轮执行" in note or "已对齐" in note


# -------------------------- over_cite 双口径（累计 vs 末轮）


def test_over_cite_reports_both_scopes():
    """两个口径必须并列，否则无法区分「模型罗列条文」与「multi 跨轮累计」。

    实测（2026-11-07）：v3 累计 0.250 / 末轮 0.333；v5 累计 0.500 / 末轮 0.542。
    末轮更高说明「多引是真实行为」而非累计假象——这个对照本身就是结论。
    """
    rows = [
        # 末轮 5 条（refs:5），累计 5 条 → 两个口径都算 over_cite
        {"id": "A", "checks": ["refs:5"], "citations": ["c1", "c2", "c3", "c4", "c5"]},
        # 末轮 2 条（合规），但累计 5 条（multi 两轮）→ 只有累计口径算
        {"id": "B", "checks": ["refs:2"], "citations": ["c1", "c2", "c3", "c4", "c5"]},
        # 末轮 3 条（不算 >3），累计 3 条
        {"id": "C", "checks": ["refs:3"], "citations": ["c1", "c2", "c3"]},
    ]
    summary = {}
    _add_over_cite_by_turn(summary, rows, max_refs=6)
    assert summary["over_cite_rate"] == round(2 / 3, 4)          # A、B 累计 >3
    assert summary["over_cite_rate_last_turn"] == round(1 / 3, 4)  # 只有 A 末轮 >3
    assert summary["max_refs"] == 6
    assert "末轮 refs" in summary["over_cite_note"]


def test_over_cite_last_turn_handles_missing_checks():
    """没有 `refs:N` 的题不能崩，也不能被误算成 over_cite。"""
    rows = [{"id": "A", "citations": ["c1", "c2", "c3", "c4"]}]  # 无 checks
    summary = {}
    _add_over_cite_by_turn(summary, rows, max_refs=6)
    assert summary["over_cite_rate"] == 1.0            # 累计 4 > 3
    assert summary["over_cite_rate_last_turn"] == 0.0  # 无末轮数据 → 不计


def test_over_cite_malformed_refs_check_does_not_crash():
    """`refs:abc` 这类畸形值要安全跳过，不能让整轮汇总崩掉。"""
    rows = [{"id": "A", "checks": ["refs:abc"], "citations": ["c1"]}]
    summary = {}
    _add_over_cite_by_turn(summary, rows, max_refs=6)
    assert summary["over_cite_rate_last_turn"] == 0.0


def test_over_cite_empty_rows():
    summary = {}
    _add_over_cite_by_turn(summary, [], max_refs=6)
    assert summary == {}


def test_over_cite_excess_excludes_reasonable_extra_citations():
    """「多引但 gold 引全」是合理补充，不算罗列——这是口径③与口径①的关键区别。

    实测（v5）：12 道 citations>3 的题里，T57/T64/T92/T95 都属「多引但 gold 全覆盖」，
    把它们算成「罗列条文」会高估 v5 的代价。
    """
    rows = [
        # gold 1 条、引 4 条但 gold 引全 → 合理补充，不計入 excess
        {"id": "OK", "gold": ["g1"], "citations": ["g1", "x", "y", "z"]},
        # gold 2 条、引 6 条、只命中 1 条 → 真罗列
        {"id": "BAD", "gold": ["g1", "g2"], "citations": ["g1", "x", "y", "z", "w", "v"]},
        # 引用数 = gold+1，不算明显多余
        {"id": "EDGE", "gold": ["g1", "g2"], "citations": ["g1", "g2", "x"]},
    ]
    summary = {}
    _add_over_cite_by_turn(summary, rows, max_refs=6)
    assert summary["over_cite_excess_ids"] == ["BAD"]
    assert summary["over_cite_covered_ids"] == ["OK"]
    # 口径①（>3）会把 OK 和 BAD 都算上——正是三个口径要并列的原因
    assert summary["over_cite_rate"] == round(2 / 3, 4)


def test_over_cite_excess_skips_refuse_items():
    """拒答题 gold=∅，`cites > gold+1` 恒成立——必须排除，否则 T80/T88 会误报。

    拒答题的「多引」属于「本该拒答却引了条文」，应计入 refusal 失败，不是 over_cite。
    """
    rows = [{"id": "R", "gold": [], "citations": ["a", "b", "c", "d"], "answerable": False}]
    summary = {}
    _add_over_cite_by_turn(summary, rows, max_refs=6)
    assert summary["over_cite_excess_ids"] == []
    assert summary["over_cite_rate"] == 1.0   # 口径① 仍如实记录 4 条 > 3


# ---------------------------- 配对对比（消除 n_passed 变化的分母陷阱）


def test_paired_delta_only_compares_both_passed(tmp_path):
    """只统计两次都 passed 的题——分母固定，差值才是同批题的真实变化。

    实测（2026-11-07 v3→v5）：n_passed 从 16 变 19，直接比 kp 均值会失真；
    配对后 12 题里 0 升 1 降 11 持平，说明 v5 对 kp 几乎无影响。
    """
    prev = tmp_path / "prev.json"
    prev.write_text(json.dumps({"rows": [
        {"id": "A", "status": "passed", "key_point_rate": 0.5, "precision": 0.8, "tokens": 5000},
        {"id": "B", "status": "passed", "key_point_rate": 0.0, "precision": 0.4, "tokens": 6000},
        {"id": "C", "status": "degraded", "key_point_rate": 0.0, "precision": None, "tokens": 9000},
    ]}, ensure_ascii=False), encoding="utf-8")
    rows = [
        {"id": "A", "status": "passed", "key_point_rate": 0.75, "precision": 0.5, "tokens": 8000},
        {"id": "B", "status": "passed", "key_point_rate": 0.25, "precision": 0.6, "tokens": 7000},
        {"id": "C", "status": "passed", "key_point_rate": 0.5, "precision": 0.7, "tokens": 9500},
    ]
    summary = {}
    _add_paired_delta(summary, rows, str(prev))
    pd = summary["paired_delta"]
    # C 在基线里不是 passed，必须排除（否则会被 n 变化污染）
    assert pd["key_point_rate"]["n"] == 2
    assert pd["key_point_rate"]["ids"] == ["A", "B"]
    assert pd["key_point_rate"]["mean_before"] == 0.25    # (0.5+0.0)/2
    assert pd["key_point_rate"]["mean_after"] == 0.5      # (0.75+0.25)/2
    assert pd["key_point_rate"]["mean_delta"] == 0.25
    assert pd["key_point_rate"]["n_up"] == 2
    # tokens 也必须只比同批题
    assert pd["tokens"]["mean_delta"] == round((3000 + 1000) / 2, 4)


def test_paired_delta_handles_missing_baseline(tmp_path):
    """基线文件读不到时不能崩，只记 error，不影响本次汇总。"""
    rows = [{"id": "A", "status": "passed", "key_point_rate": 0.5}]
    summary = {}
    _add_paired_delta(summary, rows, str(tmp_path / "nope.json"))
    assert "error" in summary["paired_delta"]


def test_paired_delta_empty_when_no_overlap(tmp_path):
    prev = tmp_path / "prev.json"
    prev.write_text(json.dumps({"rows": [{"id": "Z", "status": "passed", "key_point_rate": 0.5}]}),
                    encoding="utf-8")
    rows = [{"id": "A", "status": "passed", "key_point_rate": 0.5}]
    summary = {}
    _add_paired_delta(summary, rows, str(prev))
    assert summary["paired_delta"]["key_point_rate"] == {"n": 0}


# ------------------------ overall_ok 双口径（待人工核题会被计为失败）


def test_overall_ok_ex_review_reports_both_scopes():
    """待人工核的题（`refusal_ok=None`）会被 `bool(None)` 计为失败，两个口径要并列。

    实测 v5：含待核 18/24=0.75；剔除 T80/T88 后 18/22=0.818 —
    差 0.068，且剔除后**高于** v3 的 0.7917。不并列就会把「待核」读成「系统变差」。
    """
    rows = [
        {"id": "OK1", "answerable": True, "ok": True, "refusal_ok": None},
        {"id": "OK2", "answerable": True, "ok": True, "refusal_ok": None},
        {"id": "FAIL", "answerable": True, "ok": False, "refusal_ok": None},
        # 应拒答但作了实质回答 → judge 标 refusal_ok=None，ok=False
        {"id": "REVIEW", "answerable": False, "ok": False, "refusal_ok": None},
    ]
    summary = {"overall_ok_rate": 0.5}
    _add_overall_ok_ex_review(summary, rows)
    assert summary["overall_ok_rate_incl_review"] == 0.5
    assert summary["n_refusal_needs_review"] == 1
    assert summary["refusal_needs_review_ids"] == ["REVIEW"]
    # 剔除待核：2/3 = 0.6667
    assert summary["overall_ok_rate_ex_review"] == round(2 / 3, 4)
    assert "待人工核" in summary["overall_ok_note"]


def test_overall_ok_ex_review_ignores_normal_refusals():
    """正常走拒答出口的题（refusal_ok 为 True/False）不算待核，分母不能变。"""
    rows = [
        {"id": "A", "answerable": True, "ok": True, "refusal_ok": None},
        {"id": "R", "answerable": False, "ok": True, "refusal_ok": True},   # 正常拒答
        {"id": "R2", "answerable": False, "ok": False, "refusal_ok": False}, # 确定拒答失败
    ]
    summary = {"overall_ok_rate": 0.6667}
    _add_overall_ok_ex_review(summary, rows)
    assert summary["n_refusal_needs_review"] == 0
    assert summary["overall_ok_rate_ex_review"] == round(2 / 3, 4)   # 分母仍是 3


def test_overall_ok_ex_review_all_review_no_division_by_zero():
    """全部都是待核题时不能除零。"""
    rows = [{"id": f"R{i}", "answerable": False, "ok": False, "refusal_ok": None} for i in range(3)]
    summary = {"overall_ok_rate": 0.0}
    _add_overall_ok_ex_review(summary, rows)
    assert summary["overall_ok_rate_ex_review"] is None
    assert summary["n_refusal_needs_review"] == 3


def test_comparable_subset_single_turn_missing_turns_field():
    """没有 turns 字段的题按单轮处理（`questions.jsonl` 旧题集就是这样）。"""
    items = [{"id": "A"}]
    rows = [{"id": "A", "status": "passed", "gold": ["g1"], "citations": ["g1"], "key_point_rate": 0.5}]
    summary = {}
    _add_comparable_subset(summary, rows, items)
    assert summary["comparable_subset"]["comparable"]["n"] == 1
    assert summary["comparable_subset"]["multi_turn_mismatch"]["n"] == 0


def test_comparable_subset_empty_inputs():
    summary = {}
    _add_comparable_subset(summary, [], [])
    assert summary == {}
