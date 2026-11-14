"""命令行入口。

    python -m app.cli ingest          结构化语料并建索引
    python -m app.cli ask "问题"       单问单答
    python -m app.cli demo            跑通四类异常场景（离线，无需 API）
    python -m app.cli eval            评测集跑分
    python -m app.cli serve           启动 Web 服务
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import ConfigError, load_config
from .corpus.db import build_db
from .corpus.db import stats as db_stats
from .corpus.parser import parse_corpus, save_jsonl, validate
from .eval import run_eval
from .loop.driver import FakeDriver
from .loop.engine import Engine, RunResult
from .retrieval.bm25 import BM25Index
from .retrieval.hybrid import Retriever
from .retrieval.understanding import analyze

ROOT = Path(__file__).resolve().parent.parent


def _setup_stdout() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:  # pragma: no cover
        pass


def cmd_ingest(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    steps = 4 if cfg.retrieval.vector_enabled else 3
    print(f"[1/{steps}] 解析语料目录 {cfg.corpus.raw_dir}")
    # 多法入库：民法典 + `parser.STATUTE_SOURCES` 登记的单行法。
    # 单行法的条号连续性由 `parse_corpus` 自己校验（缺号/重号直接抛错拒绝入库），
    # 民法典这一份仍走原来的 stats 路径，保证下文打印与中止逻辑不变。
    articles, per_law = parse_corpus(cfg.corpus, ROOT)
    for _law_abbr, _st in per_law.items():
        if _law_abbr != cfg.corpus.law_abbr:
            print(f"      - {_law_abbr}: {_st.total} 条（首条 {_st.first_no} / 末条 {_st.last_no}）")
    print(f"      = 合计 {len(articles)} 条 / {len(per_law)} 部法")
    stats = per_law.get(cfg.corpus.law_abbr) or validate(articles, cfg.corpus.expected_total)
    print(f"      条数 {stats.total} / 唯一 {stats.unique} / 首条 {stats.first_no} / 末条 {stats.last_no}")
    for name, n in stats.by_file.items():
        print(f"      - {name}: {n} 条")

    if stats.missing:
        print(f"[!] 缺失条号 {len(stats.missing)} 个: {stats.missing[:20]}")
    if stats.duplicated:
        print(f"[!] 重复条号: {sorted(set(stats.duplicated))[:20]}")
    if not stats.ok():
        print("[x] 结构性校验未通过，已中止入库。请检查原文完整性。")
        return 2
    if cfg.corpus.expected_total and stats.total != cfg.corpus.expected_total:
        print(f"[!] 条数与预期 {cfg.corpus.expected_total} 不符")

    print(f"[2/{steps}] 写入条文索引 {cfg.index_path}")
    save_jsonl(articles, cfg.index_path)

    print(f"[3/{steps}] 构建 BM25 索引与 SQLite 元数据库")
    BM25Index(cfg.retrieval.bm25_k1, cfg.retrieval.bm25_b).build(articles).save(cfg.bm25_path)
    build_db(
        articles,
        cfg.db_path,
        meta={
            "law": cfg.corpus.law_name,
            "effective_date": cfg.corpus.effective_date,
            "total": len(articles),
            "source": "国家法律法规数据库方向的结构化文本",
        },
    )
    if cfg.retrieval.vector_enabled:
        print(f"[4/{steps}] 构建向量索引（{cfg.retrieval.vector_backend}: {cfg.retrieval.vector_model}）")
        from .nvidia import NvidiaError
        from .retrieval.vector import VectorIndex

        backend = (cfg.retrieval.vector_backend or "local").lower()
        client = None
        if backend == "nvidia":
            from .nvidia import NvidiaClient

            client = NvidiaClient(cfg.nvidia)
            if not client.available:
                print("[!] 缺少 NVIDIA_API_KEY，跳过向量索引；检索将退化为 BM25-only")
                print(f"[✓] 入库完成：{len(articles)} 条（无向量索引）")
                return 0
        vp = Path(str(cfg.vectors_path).replace(".npy", ".npz"))
        try:
            index = VectorIndex(cfg.retrieval.vector_model, backend=backend, client=client).build(articles)
            index.save(vp)
            print(f"      {len(index.doc_ids)} 条 × {index.matrix.shape[1]} 维 -> {vp}")
        except NvidiaError as e:
            # 索引构建失败不阻断入库：BM25 仍可用，精排也可单独工作
            print(f"[!] 向量索引构建失败：{e}")
            print("      已跳过向量层，检索退化为 BM25-only")

    print(f"[✓] 入库完成：{len(articles)} 条，索引位于 {cfg.corpus.index_dir}")
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    if not cfg.db_path.exists():
        print("[x] 数据库不存在，请先执行: python -m app.cli ingest")
        return 2
    s = db_stats(cfg.db_path)
    print(f"条文总数: {s['total']}")
    print("按编分布:")
    for k, v in s["by_part"].items():
        print(f"  {k or '(未标注)':<10}{v:>5}")
    print("时效状态:", s["by_status"])
    print("最长条文:", ", ".join(f"{x['id']}({x['char_len']}字)" for x in s["longest"]))
    print("建库元信息:", s["meta"])
    return 0


def cmd_retrieval(args: argparse.Namespace) -> int:
    """检索诊断：看清每一路召回为什么命中，用于调参与答辩演示。"""
    cfg = load_config(args.config)
    if not cfg.index_path.exists():
        print("[x] 索引不存在，请先执行: python -m app.cli ingest")
        return 2
    retriever = Retriever(cfg)
    intent = analyze(args.question)
    diag = retriever.diagnose(args.question, intent)

    print("\n【查询理解】")
    print(f"  问题: {diag['query']}")
    it = diag["intent"] or {}
    print(f"  编/章先验: {[d['name'] + ':' + str(d['score']) for d in it.get('domains', [])] or '未识别'}")
    print(f"  先验置信度: {it.get('confidence')}   显式条号: {it.get('explicit_articles') or '无'}")
    print(f"  命中词: {it.get('matched_terms')}")
    print(f"  程序法信号: {it.get('procedural')}")

    print("\n【召回明细】（RRF 融合后，含元数据先验）")
    print(f"{'#':<3}{'条号':<18}{'得分':<10}{'来源':<12}{'编/章':<28}特征")
    print("-" * 108)
    for h in diag["hits"]:
        loc = f"{h['part']}/{h['chapter']}"[:26]
        print(f"{h['rank']:<3}{h['id']:<18}{h['score']:<10.5f}{h['source']:<12}{loc:<28}{h['features']}")
    return 0


def _print_result(res: RunResult, as_json: bool = False) -> None:
    if as_json:
        print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
        return
    print("\n" + "=" * 68)
    print(f"状态: {res.status}   轮次: {res.rounds}   token: {res.tokens}   耗时: {res.elapsed_s:.2f}s")
    if res.gate:
        print(f"门控: {res.gate} — {res.gate_reason}")
    print("-" * 68)
    print(res.answer)
    if res.citations:
        print("-" * 68)
        print("引用条文:")
        for c in res.citations:
            print(f"  [{c.article_id}] {c.snippet[:60]}...")
    print(f"\n轨迹: {res.trace_path}  (session={res.session_id})")
    print("=" * 68)


def cmd_ask(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    if args.fake:
        cfg.llm.provider = "fake"
        cfg.llm.fake_mode = args.fake  # type: ignore[attr-defined]
    engine = Engine(cfg)
    # 手工单问属于真实运行，进 traces.jsonl
    res = engine.run(args.question, trace_source="qa")
    _print_result(res, args.json)
    return 0 if res.status == "passed" else 1


DEMO_CASES = [
    ("normal", "定金和订金有什么区别？"),
    ("fabricate", "我朋友借钱不还，我可以直接扣他的东西吗？"),
    ("dangling", "合同违约了可以要求赔偿吗？"),
    ("repealed", "合同法第一百零七条还适用吗？"),
    ("no_answer", "楼上装修噪音扰民怎么办？"),
    ("loop", "租赁合同到期不搬走怎么办？"),
    ("smalltalk", "你是谁？"),
]


def cmd_demo(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    print(f"语料: {cfg.index_path}")
    if not cfg.index_path.exists():
        print("[x] 索引不存在，请先执行: python -m app.cli ingest")
        return 2
    rows = []
    for mode, q in DEMO_CASES:
        print(f"\n>>> [{mode}] {q}")
        c = load_config(args.config)
        c.llm.provider = "fake"
        c.llm.fake_mode = mode  # type: ignore[attr-defined]
        # demo 声明为离线演示：关闭需要网络的向量与精排，保证断网可跑
        c.retrieval.vector_enabled = False
        c.retrieval.rerank_enabled = False
        engine = Engine(c, driver=FakeDriver(mode=mode))
        # demo 是固定脚本题，反复跑同一句；若不单独落盘会污染真实语录，
        # 让「通过率」被重复样本稀释（历史上单题重复 648 次，占样本 38%）
        res = engine.run(q, trace_source="demo")
        print(f"    status={res.status} rounds={res.rounds} citations={len(res.citations)} gate={res.gate or '-'}")
        rows.append((mode, q, res.status, res.rounds, len(res.citations), res.gate or "-"))
    print("\n" + "=" * 84)
    print(f"{'模式':<10}{'状态':<12}{'轮次':<6}{'引用':<6}{'门控':<16}问题")
    print("-" * 84)
    for mode, q, st, rd, ct, gt in rows:
        print(f"{mode:<10}{st:<12}{rd:<6}{ct:<6}{gt:<16}{q}")
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    path = Path(args.questions)
    if not path.exists():
        print(f"[x] 评测集不存在: {path}")
        return 2
    mode = args.fake or "normal"
    result = run_eval(cfg, mode=mode, questions_path=path)
    if result.get("error"):
        print(f"[x] {result['error']}")
        return 2
    s = result["summary"]
    print(f"\n评测集: {path}  样本: {s['n']}  模式: {mode if args.fake else cfg.llm.provider}")
    print("-" * 60)
    print(f"完成率        {s['completion_rate']:.1%}")
    print(f"引用精确率    {s['citation_precision']:.3f}")
    print(f"引用召回率    {s['citation_recall']:.3f}")
    if s["refusal_accuracy"] is not None:
        print(f"拒答准确率    {s['refusal_accuracy']:.1%}")
    print(f"拦截率        {s['blocked_rate']:.1%}")
    print(f"平均轮次      {s['avg_rounds']:.2f}")
    print(f"平均 token    {s['avg_tokens']}")
    print(f"平均耗时      {s['avg_elapsed']:.2f}s")
    print("-" * 60)
    for r in result["rows"]:
        flag = "✓" if r["status"] == "passed" else "×"
        print(f"{flag} {r['status']:<9} P={r['precision']:.2f} R={r['recall']:.2f} {r['question']}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    uvicorn.run("app.api.server:app", host=args.host, port=args.port, reload=False)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="civil-qa", description="民法典民事法律智能问答系统")
    p.add_argument("--config", default=None, help="配置文件路径")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("ingest", help="结构化语料并建索引")
    sp.set_defaults(func=cmd_ingest)

    sp = sub.add_parser("ask", help="单问单答")
    sp.add_argument("question")
    sp.add_argument("--fake", nargs="?", const="normal", default=None, help="使用脚本化假模型")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_ask)

    sp = sub.add_parser("demo", help="跑通异常场景")
    sp.set_defaults(func=cmd_demo)

    sp = sub.add_parser("eval", help="评测集跑分")
    sp.add_argument("--questions", default="data/eval/questions.jsonl")
    sp.add_argument("--fake", nargs="?", const="normal", default=None)
    sp.set_defaults(func=cmd_eval)

    sp = sub.add_parser("serve", help="启动 Web 服务")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8000)
    sp.set_defaults(func=cmd_serve)

    sp = sub.add_parser("stats", help="语料与索引统计")
    sp.set_defaults(func=cmd_stats)

    sp = sub.add_parser("retrieval", help="检索诊断：查看查询理解与召回明细")
    sp.add_argument("question")
    sp.set_defaults(func=cmd_retrieval)
    return p


def main(argv: list[str] | None = None) -> int:
    _setup_stdout()
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except ConfigError as exc:
        # 配置错误是「人写错了」，不是程序缺陷：给一行说明 + 退出码 2，
        # 不要甩一段 traceback 让人去猜是哪一行。
        print(f"配置错误：{exc}", file=sys.stderr)
        print("请检查 config.yaml 或 CIVIL_QA_* 环境变量。", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
