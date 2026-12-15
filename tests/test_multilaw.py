"""扩语料（2026-11-14）：单行法入库、按法检索、民法典零回归、T77 类召回改善。

铁律：本文件的任何用例都不得读写共享 data/index/**
----------------------------------------------------
其他线正在用 `data/index/**` 跑对照实验，一次 ingest 就会让他们的对照组失效。
需要索引的用例一律由 `multilaw_cfg` 在 tmp_path_factory 下自建（config.index_dir
重定向），跑完即弃；手工验证同理（见 reports/扩语料-2026-11-14.md）。

另有一条元数据分级约束写进用例：法名只能是**软维度**。一旦把法名升级成检索层硬过滤，
纯民法典问题会在多法语料上召回归零，扩语料的初衷正好反了。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from app.config import load_config
from app.corpus.db import build_db, by_law, law_stats
from app.corpus.parser import (
    STATUTE_SOURCES,
    group_by_law,
    parse_corpus,
    parse_dir,
    save_jsonl,
    validate,
)
from app.retrieval.bm25 import BM25Index
from app.retrieval.hybrid import Retriever

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
DRAFTS = ROOT / "reports" / "扩语料-评测题草案-2026-11-14.jsonl"

# 任务卡要求的 6 部必做单行法；登记表里另有 4 部加做（合伙企业法/保险法/著作权法/企业破产法）。
REQUIRED = {
    "劳动合同法": 98,
    "消费者权益保护法": 63,
    "道路交通安全法": 124,
    "民事诉讼法": 306,
    "公司法": 266,
    "个人信息保护法": 74,
}
EVAL_KEYS = {
    "id", "category", "level", "part", "question", "gold_articles", "answerable",
    "key_points", "must_not", "case_ref", "authority", "source_tier", "conclusion",
    "standard_answer",
}


@pytest.fixture(scope="module")
def corpus():
    cfg = load_config()
    return parse_corpus(cfg.corpus, ROOT)


@pytest.fixture(scope="module")
def groups(corpus):
    return group_by_law(corpus[0])


@pytest.fixture(scope="module")
def multilaw_cfg(tmp_path_factory, corpus):
    """多法临时索引（articles.jsonl + BM25），全部落在临时目录，绝不写共享索引。"""
    cfg = load_config()
    cfg.corpus.index_dir = str(tmp_path_factory.mktemp("idx-multilaw"))
    articles, _ = corpus
    save_jsonl(articles, cfg.index_path)
    BM25Index(cfg.retrieval.bm25_k1, cfg.retrieval.bm25_b).build(articles).save(cfg.bm25_path)
    return cfg


def test_required_statutes_are_registered():
    registered = {s.law_abbr for s in STATUTE_SOURCES}
    assert set(REQUIRED) <= registered, f"登记表缺: {sorted(set(REQUIRED) - registered)}"


def test_required_statutes_landed(groups):
    for abbr, want in REQUIRED.items():
        assert abbr in groups, f"{abbr} 未解析出任何条文"
        assert len(groups[abbr]) == want, f"{abbr} 条数 {len(groups[abbr])} != {want}"


def test_every_law_has_contiguous_article_numbers(groups):
    for abbr, want in REQUIRED.items():
        st = validate(groups[abbr])
        assert st.first_no == 1, f"{abbr} 首条 {st.first_no}"
        assert st.last_no == want, f"{abbr} 末条 {st.last_no} != {want}"
        assert st.missing == [], f"{abbr} 缺号 {st.missing[:5]}"
        assert st.duplicated == [], f"{abbr} 重号 {sorted(set(st.duplicated))[:5]}"


def test_every_article_carries_law_dimension(corpus):
    articles, _ = corpus
    for a in articles:
        assert a.law_abbr != ""
        assert a.statute == a.law_abbr, f"{a.id} statute 与 law_abbr 不一致"
        # 语料已扩入司法解释（如「最高人民法院关于适用《中华人民共和国民法典》
        # 合同编通则若干问题的解释」），其正式法名不以「中华人民共和国」开头。
        # 故不再假定法名前缀，改为接受两类正式法名；下面两条主断言不变。
        assert a.law.startswith("中华人民共和国") or a.law.startswith("最高人民法院"), a.law
        assert a.id == f"《{a.law_abbr}》#第{a.article_no}条"


def test_article_ids_are_unique_across_laws(corpus):
    articles, _ = corpus
    ids = [a.id for a in articles]
    assert len(ids) == len(set(ids))
    # 跨法同号必须共存：第 1 条在两部法里各自成立
    pool = set(ids)
    assert "《民法典》#第1条" in pool
    assert "《劳动合同法》#第1条" in pool


def test_required_laws_have_chapter_structure(groups):
    for abbr in REQUIRED:
        chapters = [a.chapter for a in groups[abbr] if a.chapter]
        assert chapters, f"{abbr} 一章都没识别出来"
        orphans = [a.article_no for a in groups[abbr] if not a.chapter]
        assert not orphans, f"{abbr} 有条文没有章归属: {orphans[:5]}"


def test_civil_code_is_zero_regression(groups):
    """民法典零回归：条数、条号顺序、ID、编/章/节必须与单法直读完全一致。"""
    cfg = load_config()
    base = parse_dir(RAW / "minfadian", cfg.corpus.law_name, "民法典", cfg.corpus.effective_date)
    assert len(base) == 1260
    code = groups["民法典"]
    assert [a.id for a in code] == [a.id for a in base]
    assert [a.chapter for a in code] == [a.chapter for a in base]
    assert [a.section for a in code] == [a.section for a in base]
    assert [a.text for a in code] == [a.text for a in base]
    art = next(a for a in code if a.article_no == 577)
    assert art.part == "合同编"
    assert art.chapter.startswith("第八章")
    assert "违约责任" in art.text
    assert code[-1].article_no == 1260


def test_cn_number_roundtrip_unchanged():
    """条号中阿互转是 L2 锚定的地基，扩语料不得动它。"""
    from app.corpus.cn_number import int_to_cn, parse_article_no

    for n in (1, 10, 30, 76, 98, 124, 250, 266, 306, 577, 1260):
        assert parse_article_no(int_to_cn(n)) == n
        assert parse_article_no(f"第{int_to_cn(n)}条") == n


def test_db_keeps_law_dimension(tmp_path, corpus):
    articles, _ = corpus
    db = tmp_path / "corpus.db"
    n = build_db(articles, db, meta={"total": len(articles)})
    assert n == len(articles)

    summary = law_stats(db)
    for abbr, want in REQUIRED.items():
        assert summary[abbr]["total"] == want, abbr
        assert summary[abbr]["missing"] == [], abbr

    labor = by_law(db, "劳动合同法")
    assert len(labor) == 98
    assert {r["law_abbr"] for r in labor} == {"劳动合同法"}
    assert labor[0]["id"] == "《劳动合同法》#第1条"
    assert labor[0]["statute"] == "劳动合同法"

    conn = sqlite3.connect(db)
    try:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    finally:
        conn.close()
    assert {"idx_articles_law", "idx_articles_statute"} <= names


def test_t77_labor_due_wages_is_recalled(multilaw_cfg):
    """T77：拖欠工资。扩语料前这条题在检索层一条劳动合同法都召不回。"""
    q = "公司拖欠我三个月工资，我能直接依据民法典起诉公司要工资吗？"
    hits = Retriever(multilaw_cfg).search(q, top_k=10)
    ids = [h.article.id for h in hits]
    assert "《劳动合同法》#第30条" in ids or "《劳动合同法》#第85条" in ids, ids


def test_law_name_is_soft_dimension_not_hard_filter(multilaw_cfg):
    """法名若被当成硬过滤，纯民法典问题会在多法语料上召回归零。"""
    hits = Retriever(multilaw_cfg).search("约定的违约金过高，可以请求法院调低吗？", top_k=20)
    ids = [h.article.id for h in hits]
    assert any(i.startswith("《民法典》#") for i in ids), ids


def test_eval_drafts_cover_required_laws():
    assert DRAFTS.exists(), f"缺评测题草案: {DRAFTS}"
    rows = [json.loads(x) for x in DRAFTS.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert len(rows) >= len(REQUIRED) * 2
    assert len({r["id"] for r in rows}) == len(rows), "题目 id 有重复"

    for r in rows:
        missing = EVAL_KEYS - set(r)
        assert not missing, f"{r.get('id')} 缺字段 {sorted(missing)}"
        assert r["gold_articles"], f"{r['id']} 没有 gold_articles"
        assert r["standard_answer"], f"{r['id']} 没有 standard_answer"
        for g in r["gold_articles"]:
            assert g.startswith("《") and "#第" in g and g.endswith("条"), g

    for abbr in REQUIRED:
        n = sum(1 for r in rows if any(g.startswith(f"《{abbr}》") for g in r["gold_articles"]))
        assert n >= 2, f"{abbr} 只有 {n} 道题"


def test_cross_law_question_never_drops_the_other_law(multilaw_cfg):
    """跨法问题的守卫：法名只能是软维度，加权不得把另一部法的条文整段排除。

    题面同时点名「民法典」与「拖欠工资」：只按民法典过滤会漏掉真正的规范依据，
    只按劳动合同法过滤会漏掉用户明确问到的那部法——任何方向的硬过滤都是错答案。
    这条用例存在的理由是它是**唯一不可让步的元数据纪律**：一旦法名被做成硬过滤，
    纯民法典问题会在 10 部法语料上召回归零，扩语料的收益会被同一个改动抵消掉。

    断言口径刻意只看「另一部法是否还在结果集里」，不看具体名次：名次随先验强度
    变化是允许的（那是 soft prior 的定义），整段消失才是不允许的。
    """
    q = "公司拖欠我工资，我能直接依据民法典起诉吗？"
    ret = Retriever(multilaw_cfg)

    # 断言口径（第一版写错过，教训留在这里）：
    # 要钉的是「没有被按法整段排除」，**不是**「题面点名的法必须进 top-N」。
    # 实测本题 use_domain_prior=True 时 top-20 = {劳动合同法, 民事诉讼法}，民法典一条不在——
    # 那是**排序**结果（民法典里没有能压过劳动合同法专条表述的条文），不是过滤结果。
    # 把「必须进 top-N」写成守卫，会把正常排序判成违规，而真正要防的硬过滤
    #（结果里只剩一部法）反而被这种假失败盖住。名次随先验变化是允许的，整段消失不允许。
    for prior in (True, False):
        hits = ret.search(q, top_k=20, use_domain_prior=prior)
        laws = {h.article.law_abbr for h in hits}
        assert laws, "检索结果为空"
        assert len(laws) > 1, f"use_domain_prior={prior} 时只剩一部法，疑似按法硬过滤: {laws}"
        assert "劳动合同法" in laws, f"use_domain_prior={prior} 时丢掉了规范依据: {laws}"

    # 另一侧守卫：纯民法典问题仍须召回民法典条文——证明民法典没有被别的法挤出检索面。
    pure = ret.search("约定的违约金过高，可以请求法院调低吗？", top_k=10, use_domain_prior=True)
    pure_laws = [h.article.law_abbr for h in pure]
    assert "民法典" in pure_laws, f"纯民法典问题没召回民法典条文: {pure_laws}"


def test_evidence_pool_is_not_law_restricted(multilaw_cfg):
    """硬过滤面只允许是「时效状态」，不允许出现「法名」维度。

    实现层面对应的就是 `Retriever._hard_filter`：语料全是「现行有效」时它必须返回
    None（即不过滤）。这条用例把「软维度」钉在可执行断言上，避免后续有人为了方便
    在 _hard_filter 里加一个 law 分支而无声破坏跨法召回。
    """
    ret = Retriever(multilaw_cfg)
    if {a.status for a in ret.articles} == {"现行有效"}:
        assert ret._hard_filter(None) is None  # noqa: SLF001 - 契约守卫，必须看真实实现
    else:
        pytest.skip("语料含非现行有效条文，硬过滤会正常生效，本条不适用")
