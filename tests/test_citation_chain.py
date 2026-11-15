"""三层引用核验（P0-3）的回归守卫（2026-11-15）。

三层各判什么、不许做什么，这里逐条变成断言：

1. **存在性**：废止法 / 法名不符 / 原文不一致 / 无原文可比对（unknown）四态分开判；
2. **适用性**：复用确定性判定，题面事实不明一律「信息不足」，绝不判「不适用」；
3. **论证一致性**：conclusion + claims + citations + support_status。

两条纪律的守卫：

- ``test_core_conclusion_without_support_triggers_repair_not_reject``：核心结论缺支持
  只触发定向修复（``repair``），引用**不被删掉**，不存在「整份作废」这一态；
- ``test_masking_risk_when_only_citations_removed``：只删引用、结论一字未改 → 判
  ``masking_risk``，不允许用删引用掩盖答案错误。

**反事实守卫（实测三段式，2026-11-15）**：单独把 ``verdict.py`` 的 ``if chain_switch_on():``
外层分支改成 ``if True:`` 时，``test_hook_off_is_bitwise_unchanged`` **仍然是绿的**——
因为 ``chain.run_chain`` 内层还有 ``if not on: return ChainReport(enabled=False)``，
两层任一在位都足以维持关闭态行为。故有效证伪必须**同时**中和三层
（verdict 外层 + chain 内层 + rerank 身份分支）：实测得到 ``3 failed``（且是 AssertionError，
不是缩进/语法错），还原后 sha256 逐位复原、同一组用例恢复 ``3 passed``。
这条记录本身就是教训：只看“测试写了反事实守卫”不算数，必须真跑出红。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.applicability.schema import ApplicabilityLevel
from app.config import VerifyConfig
from app.verify import chain as ch
from app.verify.anchor import extract_refs
from app.verify.verdict import Citation, VerdictResult, Verifier

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "data" / "index" / "articles.jsonl"
WANT = (282, 1199, 1200, 1201)


class _Art:
    """最小条文对象：只提供验收层实际读取的字段。"""

    def __init__(self, row: dict) -> None:
        self.id = row["id"]
        self.law = row["law"]
        self.law_abbr = row["law_abbr"]
        self.article_no = row["article_no"]
        self.article_no_cn = row["article_no_cn"]
        self.text = row["text"]

    def context_label(self) -> str:
        return ""


class MiniRetriever:
    """鸭子类型检索器。只实现验收层需要的只读接口，不触网、不读索引。"""

    def __init__(self, rows: list[dict]) -> None:
        self._arts = {r["id"]: _Art(r) for r in rows}
        self.by_no: dict = {}

    def get(self, article_id: str):
        return self._arts.get(article_id)

    def exists(self, law_abbr: str, no: int) -> bool:
        return any(a.law_abbr == law_abbr and a.article_no == no for a in self._arts.values())

    def law_of_no(self, no: int):
        return None


@pytest.fixture(scope="module")
def rows():
    if not CORPUS.exists():
        pytest.skip("语料缺失")
    got: dict[int, dict] = {}
    for line in CORPUS.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        d = json.loads(line)
        if d.get("law_abbr") == "民法典" and d.get("article_no") in WANT:
            got[d["article_no"]] = d
    missing = [n for n in WANT if n not in got]
    if missing:
        pytest.skip(f"语料缺条文 {missing}")
    return got


@pytest.fixture(scope="module")
def retriever(rows):
    return MiniRetriever([rows[n] for n in WANT])


def _cite(retriever: MiniRetriever, article_id: str) -> Citation:
    art = retriever.get(article_id)
    return Citation(
        article_id=art.id,
        law=art.law,
        article_no=art.article_no,
        article_no_cn=art.article_no_cn,
        snippet=art.text[:160],
        context="",
    )


def _ids(answer: str) -> set[str]:
    return {r.id for r in extract_refs(answer) if r.id}


# ---------------- 1. 第 1 层：存在性 ----------------


def test_existence_ok_on_real_article(rows, retriever):
    got = ch.check_existence([_cite(retriever, rows[282]["id"])], retriever)
    assert len(got) == 1
    assert got[0].status == ch.EXIST_OK and got[0].clean
    assert got[0].text_consistent is True
    assert got[0].law_name_ok is True


def test_existence_text_mismatch_is_not_blocking(rows, retriever):
    c = Citation(
        article_id=rows[282]["id"],
        law=rows[282]["law"],
        article_no=282,
        article_no_cn="第二百八十二条",
        snippet="物业服务企业应当将全部广告收入无偿返还全体业主",
    )
    got = ch.check_existence([c], retriever)[0]
    assert got.status == ch.EXIST_TEXT_MISMATCH
    assert got.text_consistent is False
    assert got.blocking is False, "原文不一致交给定向修复，不当作悬空引用直接作废"


def test_existence_law_mismatch_is_blocking(rows, retriever):
    c = Citation(
        article_id=rows[282]["id"],
        law="中华人民共和国保险法",
        article_no=282,
        article_no_cn="第二百八十二条",
        snippet="",
    )
    got = ch.check_existence([c], retriever)[0]
    assert got.status == ch.EXIST_NOT_IN_LAW and got.blocking


def test_existence_repealed_law_is_blocking():
    c = Citation(
        article_id="《合同法》#第107条",
        law="合同法",
        article_no=107,
        article_no_cn="第一百零七条",
        snippet="",
    )
    got = ch.check_existence([c], MiniRetriever([]))[0]
    assert got.status == ch.EXIST_REPEALED and got.blocking


def test_existence_unknown_when_no_source_text():
    c = Citation(article_id="《民法典》#第9999条", law="民法典", article_no=9999, article_no_cn="", snippet="")
    got = ch.check_existence([c], MiniRetriever([]))[0]
    assert got.status == ch.EXIST_UNKNOWN and got.blocking is False


# ---------------- 2. 第 2 层：适用性 ----------------


def test_applicability_layer_flags_tier_conflict(rows, retriever):
    q = "我5岁的女儿在幼儿园被同班小朋友拉倒"
    got = ch.check_applicability(q, [_cite(retriever, rows[1200]["id"])], retriever)
    assert got[0].applicability is ApplicabilityLevel.NOT_APPLICABLE
    assert got[0].conflicts


def test_applicability_layer_never_judges_without_facts(rows, retriever):
    got = ch.check_applicability("押金不退怎么办", [_cite(retriever, rows[1199]["id"])], retriever)
    assert got[0].applicability is ApplicabilityLevel.INSUFFICIENT
    assert got[0].conflicts == ()


# ---------------- 3. 第 3 层：论证一致性 ----------------


def test_claims_split_and_support_mapping(rows):
    aid = rows[282]["id"]
    ans = "《民法典》第282条规定，共有部分产生的收入属于业主共有。\n因此物业应当返还广告收入。"
    claims = ch.split_claims(ans)
    assert [c.kind for c in claims] == ["claim", "conclusion"]
    emap = {aid: ch.ExistenceCheck(aid, status=ch.EXIST_OK)}
    got = ch._support(claims, emap)
    assert got[0].support_status == "supported"
    assert got[1].support_status == "unsupported"
    assert ch.core_claim(got) is got[1]


def test_core_conclusion_without_support_triggers_repair_not_reject(rows, retriever):
    aid = rows[282]["id"]
    ans = "《民法典》第282条规定，共有部分产生的收入在扣除合理成本后属于业主共有。\n因此，物业应当返还电梯广告收入。"
    rep = ch.run_chain("电梯广告收入归谁", ans, [_cite(retriever, aid)], retriever, enabled=True)
    assert rep.verdict == ch.VERDICT_REPAIR
    assert rep.core_kind == "conclusion" and rep.core_status == "unsupported"
    assert "chain:repair" in rep.checks
    assert not hasattr(ch, "VERDICT_REJECT"), "不得存在「整份作废」这一态"


def test_partial_when_core_supported_but_side_claim_missing(rows, retriever):
    aid = rows[282]["id"]
    ans = "业主有权要求物业公示广告收入。\n因此，依据《民法典》第282条规定，物业应当返还广告收入。"
    rep = ch.run_chain("电梯广告收入归谁", ans, [_cite(retriever, aid)], retriever, enabled=True)
    assert rep.verdict == ch.VERDICT_PARTIAL
    assert rep.core_status == "supported"


def test_masking_risk_when_only_citations_removed(rows, retriever):
    aid = rows[282]["id"]
    ans = "因此，共有部分收入属于业主共有。"
    rep = ch.run_chain(
        "电梯广告收入归谁",
        ans,
        [_cite(retriever, aid)],
        retriever,
        stripped=[aid],
        answer_before_strip=ans,
        enabled=True,
    )
    assert rep.masking_risk is True
    assert "chain:masking_risk" in rep.checks
    assert rep.verdict == ch.VERDICT_REPAIR


def test_no_masking_risk_when_conclusion_changed(rows, retriever):
    aid = rows[282]["id"]
    before = "因此，广告收入归物业所有。"
    after = "因此，广告收入在扣除合理成本后属于业主共有。"
    rep = ch.run_chain(
        "电梯广告收入归谁",
        after,
        [_cite(retriever, aid)],
        retriever,
        stripped=[aid],
        answer_before_strip=before,
        enabled=True,
    )
    assert rep.masking_risk is False, "改了结论属正当修法，不得继续判掩盖"


def test_masking_risk_is_conservative_when_pre_strip_unknown(rows, retriever):
    aid = rows[282]["id"]
    rep = ch.run_chain(
        "x", "因此，共有部分收入属于业主共有。", [_cite(retriever, aid)], retriever, stripped=[aid], enabled=True
    )
    assert rep.masking_risk is True, "拿不到剥离前原文时按风险处理，不按安全处理"


# ---------------- 4. 开关：默认关、关掉逐位不变 ----------------


def test_switch_defaults_off(monkeypatch):
    monkeypatch.delenv(ch.SWITCH_ENV, raising=False)
    assert ch.switch_on() is False
    assert ch.switch_on({ch.SWITCH_ENV: "0"}) is False
    assert ch.switch_on({ch.SWITCH_ENV: "1"}) is True


def test_run_chain_off_returns_empty_report(rows, retriever):
    rep = ch.run_chain("q", "a", [], retriever, enabled=False)
    assert rep.enabled is False
    assert rep.verdict == ch.VERDICT_OK
    assert rep.checks == [] and rep.claims == [] and rep.existence == []


def test_verdict_result_defaults_unchanged():
    r = VerdictResult(status="pass", answer="x")
    assert r.chain == [] and r.checks == [] and r.step == ""


def test_hook_off_is_bitwise_unchanged(rows, retriever, monkeypatch):
    monkeypatch.delenv(ch.SWITCH_ENV, raising=False)
    ans = "因此，依据《民法典》第282条规定，物业应当返还广告收入。"
    res = Verifier(retriever, VerifyConfig()).verify(
        ans, evidence_ids=_ids(ans), ever_searched=True, question="电梯广告收入归谁"
    )
    assert res.status == "pass"
    assert res.step == "pass"
    assert res.answer == ans
    assert res.chain == []
    assert not any(c.startswith("chain:") for c in res.checks)


def test_hook_on_makes_the_same_answer_repair(rows, retriever, monkeypatch):
    monkeypatch.setenv(ch.SWITCH_ENV, "1")
    ans = "《民法典》第282条规定，共有部分产生的收入在扣除合理成本后属于业主共有。\n因此，物业应当返还广告收入。"
    res = Verifier(retriever, VerifyConfig()).verify(
        ans, evidence_ids=_ids(ans), ever_searched=True, question="电梯广告收入归谁"
    )
    assert res.status == "retry"
    assert res.step == "chain_repair"
    assert res.citations, "定向修复不得整份作废：引用必须保留"
    assert res.chain and all(c.startswith("chain:") for c in res.chain)
    assert "不得只删引用而保留结论" in res.feedback


def test_hook_on_keeps_partial_answer_passing(rows, retriever, monkeypatch):
    monkeypatch.setenv(ch.SWITCH_ENV, "1")
    ans = "业主有权要求物业公示广告收入。\n因此，依据《民法典》第282条规定，物业应当返还广告收入。"
    res = Verifier(retriever, VerifyConfig()).verify(
        ans, evidence_ids=_ids(ans), ever_searched=True, question="电梯广告收入归谁"
    )
    assert res.status == "pass"
    assert res.step == "chain_partial"
    assert res.chain and all(c.startswith("chain:") for c in res.chain)
