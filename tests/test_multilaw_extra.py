"""扩语料加做 4 部（2026-11-15）：登记表补登记 + 8 道评测题的回归守卫。

背景：`reports/扩语料-2026-11-14.md` §2.4 与 §10.2 记着「加做 4 部（合伙企业法 109、
保险法 185、著作权法 67、企业破产法 136 = 497 条）已入库但未登记 `STATUTE_SOURCES`、
未出题」。本文件把那半个未验证项钉成可执行断言：
  - 4 部必须在登记表里，条数取原文自检结果；
  - 生效日期只许填原文附则明载的施行日，未核的留空（不许凭记忆填）；
  - 8 道题的字段集合必须与 `data/eval/case_testset_v1.jsonl` 完全一致（缺失 0、多余 0）；
  - 8 道题的 gold 必须全部能在语料池里命中——编造条号是本项目唯一的致命错误。

铁律：本文件不读写共享 `data/index/**`，也不跑 ingest；只用 `parse_corpus` 的解析层结果。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import load_config
from app.corpus.parser import STATUTE_SOURCES, parse_corpus

ROOT = Path(__file__).resolve().parent.parent
DRAFTS = ROOT / "reports" / "扩语料-评测题草案-加做4部-2026-11-15.jsonl"
REF = ROOT / "data" / "eval" / "case_testset_v1.jsonl"

# 加做 4 部：条数来自 data/raw/单行法 原文的条号连续性自检（首条 1、末条 = 条数、缺号 0、重号 0）。
EXTRA = {
    "合伙企业法": 109,
    "保险法": 185,
    "著作权法": 67,
    "企业破产法": 136,
}
# 四部的施行日都能从原文末条取证：合伙企业法第 109 条（2007-06-01）、企业破产法
# 第 136 条（2007-06-01）、保险法第 185 条（2009-10-01）、著作权法第 67 条（1991-06-01）。
# **限定**：保险法 / 著作权法的语料是修正文本（2015 / 2020 年第三次修正），末条载明的是
# 原始施行日；修正决定的施行日原文未载，故 note 里注明，别读成「现行版本自该日施行」。
# 本条守的是「只有原文取证过才许填」，不是「必须留空」——留空的守卫见下面第二个循环。
VERIFIED_EFFECTIVE_DATE = {
    "合伙企业法": "2007-06-01",
    "企业破产法": "2007-06-01",
    "保险法": "2009-10-01",
    "著作权法": "1991-06-01",
}


@pytest.fixture(scope="module")
def corpus():
    cfg = load_config()
    return parse_corpus(cfg.corpus, ROOT)


@pytest.fixture(scope="module")
def registered():
    return {s.law_abbr: s for s in STATUTE_SOURCES}


def test_extra_statutes_are_registered(registered):
    missing = sorted(set(EXTRA) - set(registered))
    assert not missing, f"登记表缺: {missing}"
    for abbr, want in EXTRA.items():
        src = registered[abbr]
        assert src.expected_total == want, f"{abbr} 登记条数 {src.expected_total} != {want}"
        assert (ROOT / src.dir).is_dir(), f"{abbr} 语料目录不存在: {src.dir}"
        assert src.law.startswith("中华人民共和国"), src.law


def test_extra_effective_date_only_when_verified(registered):
    """未核到的生效日期必须留空——凭记忆填日期是本线禁止的编造形态之一。"""
    for abbr, date in VERIFIED_EFFECTIVE_DATE.items():
        assert registered[abbr].effective_date == date, abbr
    for abbr in set(EXTRA) - set(VERIFIED_EFFECTIVE_DATE):
        assert registered[abbr].effective_date == "", f"{abbr} 生效日期未核，必须留空"


def test_extra_statutes_landed(corpus):
    _, per_law = corpus
    for abbr, want in EXTRA.items():
        assert abbr in per_law, f"{abbr} 未解析出任何条文"
        st = per_law[abbr]
        assert st.total == want, f"{abbr} 条数 {st.total} != {want}"
        assert st.unique == want, f"{abbr} 唯一条号 {st.unique} != {want}"
        assert st.first_no == 1, f"{abbr} 首条 {st.first_no}"
        assert st.last_no == want, f"{abbr} 末条 {st.last_no} != {want}"
        assert st.missing == [], f"{abbr} 缺号 {st.missing[:5]}"
        assert st.duplicated == [], f"{abbr} 重号 {sorted(set(st.duplicated))[:5]}"


def test_corpus_total_after_extra_registration(corpus, registered):
    """登记生效后语料总数 = 民法典 1260 + 登记表各部期望条数之和（2191 → 2688）。"""
    articles, _ = corpus
    expect = 1260 + sum(s.expected_total for s in registered.values())
    assert len(articles) == expect
    # 口径演进（每步都有 docs/specs 记录）：2191 →(加做 4 部 497 条) 2688
    # →(2026-11-24 司法解释入库) 3154。见
    # docs/specs/优化方案与优先级-2026-11-24.md 第 17 行「2688→3154 后 R@10 0.647→0.567」。
    # 硬编码值随语料扩容更新，但 `len(articles) == expect` 仍是主断言。
    assert expect == 3154, "语料总数变了就要同步本断言与 docs/specs 的口径记录"
    code = [a for a in articles if a.law_abbr == "民法典"]
    assert len(code) == 1260, "民法典条数被扩语料污染"
    assert code[-1].article_no == 1260


def test_extra_eval_drafts_schema_and_gold(corpus):
    """8 道题：字段与既有 schema 完全对齐，gold 全部在语料池命中，4 部各 2 题。"""
    assert DRAFTS.exists(), f"缺评测题草案: {DRAFTS}"
    articles, _ = corpus
    pool = {a.id for a in articles}
    ref_keys = set(json.loads(REF.read_text(encoding="utf-8").splitlines()[0]))
    rows = [json.loads(x) for x in DRAFTS.read_text(encoding="utf-8").splitlines() if x.strip()]

    assert len(rows) == len(EXTRA) * 2, f"题目数 {len(rows)} != {len(EXTRA) * 2}"
    assert len({r["id"] for r in rows}) == len(rows), "题目 id 有重复"

    for r in rows:
        assert set(r) == ref_keys, (
            f"{r.get('id')} 字段与既有 schema 不一致：缺失 {sorted(ref_keys - set(r))}，"
            f"多余 {sorted(set(r) - ref_keys)}"
        )
        assert r["answerable"] is True
        assert r["gold_articles"] and r["standard_answer"] and r["key_points"]
        assert r["must_not"] and r["case_ref"] and r["authority"]
        assert all(g.startswith("《") and "#第" in g and g.endswith("条") for g in r["gold_articles"])
        for g in r["gold_articles"]:
            assert g in pool, f"{r['id']} 的 gold {g} 不在语料里（编造条号）"

    for abbr in EXTRA:
        n = sum(1 for r in rows if any(g.startswith(f"《{abbr}》") for g in r["gold_articles"]))
        assert n >= 2, f"{abbr} 只有 {n} 道题"
