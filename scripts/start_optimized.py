"""在本机复用公平对照实验配置。--check 只执行本地预检和检索，不请求生成。"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dotenv import dotenv_values

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import fair_profile, start_platform

WORK = fair_profile.ROOT / "tests" / "_tmp" / "optimized-demo"
WEB = fair_profile.ROOT / "web" / "dist" / "index.html"
GOOGLE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
GOOGLE_MODEL = "gemini-3.1-flash-lite"
NIM_MODELS = {
    "super": fair_profile.MODEL,
    "ultra": "nvidia/nemotron-3-ultra-550b-a55b",
    "lightning": "nvidia/nemotron-3.5-lightning-30b-a3b",
}


class PreflightError(Exception):
    """只显示面向用户的提示，避免把底层配置或凭据打印到终端。"""


def probe(retriever, top_k: int) -> None:
    health = retriever.health
    if not (health["vector_backend"] == health["rerank_backend"] == "onnx"
            and health["vector_active"] and health["rerank_active"] and not health["degraded"]):
        raise PreflightError("本地向量检索或精排未加载，请检查 data/local-hybrid 下的索引和模型。")

    question = "借给朋友的钱没定还款日，可以要求他现在还钱吗？"
    hits, record = retriever.search_with_record(question, top_k, question=question)
    if not (record["vector_active"] and record["rerank_attempted"] and record["rerank_active"]
            and record["degraded"] is False and {"bm25", "vector"}.issubset(record["recall_layers"])
            and any("vector_rank" in hit.features for hit in hits)
            and any(hit.features.get("rerank") is not None for hit in hits)):
        raise PreflightError("混合检索试查未通过，已停止启动。请检查 ONNX 模型和索引是否配套。")


def activate_google() -> None:
    """Only bind the dedicated Google credential to the official compatibility endpoint."""
    key = (os.environ.get("GEMINI_API_KEY") or
           dotenv_values(fair_profile.ROOT / ".env", interpolate=False).get("GEMINI_API_KEY") or "").strip()
    if not key or key.startswith("nvapi-"):
        raise PreflightError("请先在 .env 中设置独立的 GEMINI_API_KEY。")
    os.environ.update(GEMINI_API_KEY=key, CIVIL_QA_API_KEY=key, CIVIL_QA_MODEL=GOOGLE_MODEL,
                      CIVIL_QA_BASE_URL=GOOGLE_URL, CIVIL_QA_DISABLE_THINKING="0")


def preflight(work: Path, google: bool, nim: str | None = None) -> None:
    # runtime 在导入时读取环境并缓存配置。预检与 uvicorn 必须使用同一个检索器。
    from app.api import runtime

    cfg = runtime.cfg()
    if google:
        llm = cfg.llm
        if not (llm.api_key == os.environ["GEMINI_API_KEY"] and llm.base_url == GOOGLE_URL
                and llm.model == GOOGLE_MODEL and llm.api_style == llm.provider == "openai"
                and not llm.disable_thinking):
            raise PreflightError("Google 接口配置不匹配，请使用独立进程启动。")
    elif nim:
        llm = cfg.llm
        if not (llm.api_key and llm.api_key == os.environ.get("NVIDIA_API_KEY")
                and llm.base_url == fair_profile.ENDPOINT and llm.model == NIM_MODELS[nim]
                and llm.provider == llm.api_style == "openai" and llm.disable_thinking):
            raise PreflightError("请核对 NVIDIA_API_KEY、端点和所选试用模型，请使用独立进程启动。")
    else:
        try:
            fair_profile.check_config(cfg)
        except RuntimeError:
            raise PreflightError("请检查 .env 的 NVIDIA_API_KEY 和公平对照实验配置。") from None
    if Path(cfg.corpus.index_dir).resolve() != (fair_profile.ASSETS / "index").resolve():
        raise PreflightError("未加载优化版专用索引。")
    if any(Path(db).resolve().parent != work.resolve()
           for db in (cfg.auth.db_path, cfg.observability.db_path)):
        raise PreflightError("当前进程未使用独立的演示数据库，请在新进程中启动。")
    retriever = runtime.retriever()
    coverage = runtime.corpus_coverage(cfg.corpus, retriever.articles)
    if coverage["status"] != "complete":
        raise PreflightError("法条覆盖不完整，请检查 data/local-hybrid/index。")
    probe(retriever, cfg.retrieval.top_k)
    print(f"[通过] {coverage['complete_laws']} 部法律及司法解释，{coverage['covered_articles']} 条。"
          "BM25、本地 ONNX 向量检索和精排均已参与试查。")


def pin_demo_provider(application=None) -> None:
    """Prevent administrative actions from redirecting a demo process's service key."""
    from fastapi.responses import JSONResponse

    if application is None:
        from app.api.server import app
        application = app

    @application.middleware("http")
    async def demo_provider(request, call_next):
        route = (request.method, request.url.path.rstrip("/"))
        blocked = route in {("PUT", "/api/config"), ("POST", "/api/models/test")}
        if route == ("POST", "/api/ask"):
            try:
                payload = await request.json()
            except ValueError:
                return JSONResponse({"detail": "请求应为 JSON 对象。"}, status_code=400)
            blocked = not isinstance(payload, dict) or bool(payload.get("overrides"))
        if blocked:
            return JSONResponse({"detail": "演示模式固定服务商与配置，切换模型请重新启动。"}, status_code=403)
        return await call_next(request)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--check", action="store_true", help="仅预检，无需联网，不启动服务")
    provider = parser.add_mutually_exclusive_group()
    provider.add_argument("--google", action="store_true", help="改用独立的 Google Gemini 演示配置")
    provider.add_argument("--nim", choices=NIM_MODELS, help="选择本次通过中文计划测试的 NVIDIA 托管模型")
    parser.add_argument("--focused", action="store_true", help="使用第三轮证据补全、引用预算与数值核验")
    parser.add_argument("--event-years", action="store_true", help="配合 --focused 试用复测后新增的案情年份核验")
    parser.add_argument("--grounded", action="store_true", help="第四轮数值来源、金额复算与引用核查")
    parser.add_argument("--issue-review", action="store_true", help="在第四轮配置中启用逐争点提示及提交核对")
    parser.add_argument("--issue-paragraph", action="store_true", help="试用段内引文归属，包含逐争点提示及提交核对")
    parser.add_argument("--issue-mixed", action="store_true", help="在段内核对基础上检查同一句中的多条引用")
    parser.add_argument("--port", type=int, default=8000, help="本机端口，默认 8000")
    args = parser.parse_args(argv)
    if args.issue_mixed:
        args.issue_paragraph = True
    if args.issue_paragraph:
        args.issue_review = True
    if args.issue_review:
        args.grounded = True
    if args.grounded:
        args.focused = args.event_years = True
    if args.event_years and not args.focused:
        parser.error("--event-years 需与 --focused 配合使用")
    if not 1 <= args.port <= 65535:
        parser.error("端口范围为 1 到 65535")
    work = WORK.parent / "optimized-demo-google" if args.google else WORK
    if args.nim:
        work = work.with_name(work.name + "-nim-" + args.nim)
    if args.focused:
        work = work.with_name(work.name + "-focused")
    if args.event_years:
        work = work.with_name(work.name + "-years")
    if args.grounded:
        work = work.with_name(work.name + "-grounded")
    if args.issue_review:
        work = work.with_name(work.name + "-issue-review")
    if args.issue_paragraph:
        work = work.with_name(work.name + "-paragraph")
    if args.issue_mixed:
        work = work.with_name(work.name + "-mixed")
    try:
        fair_profile.activate(work)
        if args.nim:
            os.environ["CIVIL_QA_MODEL"] = NIM_MODELS[args.nim]
        os.environ["CIVIL_QA_FOCUSED"] = "1" if args.focused else "0"
        os.environ["CIVIL_QA_EVENT_YEARS"] = "1" if args.event_years else "0"
        os.environ["CIVIL_QA_GROUNDED"] = "1" if args.grounded else "0"
        os.environ.update(CIVIL_QA_ISSUE_GUIDE=str(int(args.issue_review)),
                          CIVIL_QA_ISSUE_CHECK=str(int(args.issue_review)),
                          CIVIL_QA_ISSUE_PARAGRAPH=str(int(args.issue_paragraph)),
                          CIVIL_QA_ISSUE_MIXED=str(int(args.issue_mixed)))
        if args.focused:
            os.environ.update(CIVIL_QA_REF_BUDGET="0", CIVIL_QA_FINAL_BACKFILL="0", CIVIL_QA_DOMAIN_ROUTE="0")
        # Uvicorn worker re-imports would bypass the process-local demo middleware.
        os.environ["WEB_CONCURRENCY"] = "1"
        if args.google:
            activate_google()
        os.environ["CIVIL_QA_LOCAL_DEMO"] = "1"
        if args.check:
            os.environ["CIVIL_QA_OBS"] = "0"
        if not WEB.is_file():
            raise PreflightError("缺少 web/dist/index.html，请先运行 python scripts/build_web.py。")
        preflight(work, args.google, args.nim)
        if args.nim:
            print("[NVIDIA] 当前进程选用 " + NIM_MODELS[args.nim])
        if args.issue_review:
            print("[实验] 已启用争点提示和提交核对。")
        if args.issue_mixed:
            print("[实验] 已启用段内归属和同句并引核对。")
    except PreflightError as exc:
        print(f"[失败] {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"[失败] 本地预检异常（{type(exc).__name__}），请检查依赖、配置及索引文件。", file=sys.stderr)
        return 2

    if args.check:
        print("本地预检完成，未请求生成，未验证远端密钥有效性或额度。")
        return 0
    print(f"演示数据保存在 {work}")
    model = "Google " + GOOGLE_MODEL if args.google else "NVIDIA " + NIM_MODELS[args.nim or "super"]
    print(f"提问时会将问题与上下文发送至 {model}，请勿输入敏感信息。")
    pin_demo_provider()
    return start_platform.main(["--host", "127.0.0.1", "--port", str(args.port)])


if __name__ == "__main__":
    raise SystemExit(main())
