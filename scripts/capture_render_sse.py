"""Capture one public Render SSE answer without writing under the repository path.

The default output directory is the operating system temporary directory. This
keeps Windows users away from the repository's non-ASCII path and from shared
agent work directories that can be read-only. The script sends exactly one
request and never retries it.
"""

from __future__ import annotations

import argparse
import json
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


DEFAULT_QUESTION = "房东不退押金怎么办？"


def _default_path(suffix: str) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return Path(tempfile.gettempdir()) / f"civilqa-render-sse-{stamp}{suffix}"


def _write_text(path: Path, text: str) -> None:
    path = path.expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _ready(base: str, timeout: float) -> dict[str, Any]:
    url = f"{base.rstrip('/')}/api/ready"
    started = time.perf_counter()
    req = urllib.request.Request(url, headers={"User-Agent": "civil-qa-render-sse/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            body = response.read()
            payload = json.loads(body.decode("utf-8"))
            coverage = payload.get("corpus_coverage") or {}
            retrieval = payload.get("retrieval") or {}
            return {
                "http_status": response.status,
                "elapsed_s": round(time.perf_counter() - started, 3),
                "ok": bool(payload.get("ok")),
                "degraded": payload.get("degraded"),
                "articles": payload.get("articles"),
                "laws": coverage.get("complete_laws"),
                "expected_articles": coverage.get("expected_articles"),
                "expected_laws": coverage.get("expected_laws"),
                "vector_active": retrieval.get("vector_active"),
                "rerank_active": retrieval.get("rerank_active"),
                "retrieval_backend": retrieval.get("vector_backend"),
                "rerank_backend": retrieval.get("rerank_backend"),
            }
    except urllib.error.HTTPError as exc:
        return {
            "http_status": exc.code,
            "elapsed_s": round(time.perf_counter() - started, 3),
            "ok": False,
            "error": "HTTPError",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "http_status": None,
            "elapsed_s": round(time.perf_counter() - started, 3),
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
        }


def capture(base: str, question: str, timeout: float) -> dict[str, Any]:
    encoded = urllib.parse.quote(question)
    url = f"{base.rstrip('/')}/api/chat/stream?question={encoded}"
    started_at = datetime.now(timezone.utc)
    started = time.perf_counter()
    result: dict[str, Any] = {
        "base": base.rstrip("/"),
        "question": question,
        "path": "/api/chat/stream",
        "started_at_utc": started_at.isoformat().replace("+00:00", "Z"),
        "http_status": None,
        "content_type": None,
        "first_data_at_s": None,
        "done_at_s": None,
        "total_s": None,
        "event_names": [],
        "data_types": [],
        "data_frames": 0,
        "parse_errors": [],
        "result": None,
        "error": None,
    }
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "text/event-stream",
            "Cache-Control": "no-cache",
            "User-Agent": "civil-qa-render-sse/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result["http_status"] = response.status
            result["content_type"] = response.headers.get("Content-Type", "")
            while True:
                line = response.readline()
                elapsed = time.perf_counter() - started
                if not line:
                    break
                if line.startswith(b"event:"):
                    name = line[6:].strip().decode("utf-8", "replace")
                    result["event_names"].append(name)
                    if name == "done" and result["done_at_s"] is None:
                        result["done_at_s"] = round(elapsed, 3)
                    continue
                if not line.startswith(b"data:"):
                    continue
                result["data_frames"] += 1
                if result["first_data_at_s"] is None:
                    result["first_data_at_s"] = round(elapsed, 3)
                raw = line[5:].strip()
                if not raw:
                    continue
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except Exception as exc:  # noqa: BLE001
                    result["parse_errors"].append(type(exc).__name__)
                    continue
                kind = payload.get("type") if isinstance(payload, dict) else None
                result["data_types"].append(kind)
                if kind != "result" or not isinstance(payload, dict):
                    continue
                data = payload.get("data") or {}
                citations = data.get("citations") or []
                result["result"] = {
                    "status": data.get("status"),
                    "gate": data.get("gate"),
                    "rounds": data.get("rounds"),
                    "tokens": data.get("tokens"),
                    "answer_exists": bool(data.get("answer")),
                    "answer_chars": len(data.get("answer") or ""),
                    "citation_count": len(citations),
                    "citations": [
                        {
                            "law": citation.get("law"),
                            "article_no": citation.get("article_no"),
                            "article_id": citation.get("article_id"),
                        }
                        for citation in citations
                        if isinstance(citation, dict)
                    ],
                    "evidence_stats": data.get("evidence_stats"),
                }
    except urllib.error.HTTPError as exc:
        result["http_status"] = exc.code
        result["error"] = f"HTTPError {exc.code}"
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        result["total_s"] = round(time.perf_counter() - started, 3)
    return result


def _markdown(record: dict[str, Any], ready: dict[str, Any], json_path: Path) -> str:
    answer = record.get("result") or {}
    citations = answer.get("citations") or []
    lines = [
        "# Render 真实 SSE 与最终回答复核",
        "",
        f"目标地址为 `{record['base']}`。固定问题为“{record['question']}”。本次只发送一题，没有登录，也没有重试。",
        "",
        "## 就绪探针",
        "",
        f"`/api/ready` 返回 HTTP {ready.get('http_status')}，`ok={ready.get('ok')}`，`degraded={ready.get('degraded')}`，语料 {ready.get('laws')} 部法、{ready.get('articles')} 条，向量启用为 `{ready.get('vector_active')}`，精排启用为 `{ready.get('rerank_active')}`。",
        "",
        "## SSE 证据",
        "",
        f"HTTP 状态为 `{record.get('http_status')}`，Content-Type 为 `{record.get('content_type')}`。收到 {record.get('data_frames')} 个 data 帧，首个 data 帧在 {record.get('first_data_at_s')} 秒，done 事件在 {record.get('done_at_s')} 秒，总耗时 {record.get('total_s')} 秒。",
        "",
        f"显式 SSE 事件名序列为 `{', '.join(record.get('event_names') or [])}`。数据类型序列为 `{', '.join(str(item) for item in record.get('data_types') or [])}`。",
        "",
        "## 最终回答",
        "",
        f"状态为 `{answer.get('status')}`，答案存在为 `{answer.get('answer_exists')}`，答案字符数为 `{answer.get('answer_chars')}`，引用数量为 `{answer.get('citation_count')}`，轮次为 `{answer.get('rounds')}`。",
        "",
        "引用条目如下",
        "",
    ]
    if citations:
        for item in citations:
            identity = item.get("article_id")
            suffix = f"（`{identity}`）" if identity else ""
            lines.append(f"- {item.get('law')} 第 {item.get('article_no')} 条{suffix}")
    else:
        lines.append("- 无引用条目")
    lines.extend(
        [
            "",
            f"原始结构化记录保存在 `{json_path}`。报告没有写入完整回答正文，只保存答案存在性、长度和引用元数据。",
        ]
    )
    if record.get("error"):
        lines.extend(["", f"采集错误为 `{record['error']}`。"])
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="https://civil-qa.onrender.com")
    parser.add_argument("--question", default=DEFAULT_QUESTION)
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--output", type=Path, default=None, help="UTF-8 JSON output path")
    parser.add_argument("--report", type=Path, default=None, help="UTF-8 Markdown report path")
    args = parser.parse_args()

    json_path = (args.output or _default_path(".json")).expanduser().resolve()
    report_path = (args.report or json_path.with_suffix(".md")).expanduser().resolve()
    ready = _ready(args.base, min(args.timeout, 30.0))
    record = capture(args.base, args.question, args.timeout)
    record["ready"] = ready
    _write_text(json_path, json.dumps(record, ensure_ascii=False, indent=2))
    _write_text(report_path, _markdown(record, ready, json_path))
    summary = {
        "json": str(json_path),
        "report": str(report_path),
        "ready": ready,
        "http_status": record.get("http_status"),
        "content_type": record.get("content_type"),
        "first_data_at_s": record.get("first_data_at_s"),
        "done_at_s": record.get("done_at_s"),
        "total_s": record.get("total_s"),
        "data_frames": record.get("data_frames"),
        "event_names": record.get("event_names"),
        "data_types": record.get("data_types"),
        "result": record.get("result"),
        "error": record.get("error"),
    }
    print(json.dumps(summary, ensure_ascii=True))
    final = record.get("result") or {}
    return 0 if record.get("http_status") == 200 and record.get("done_at_s") is not None and final.get("answer_exists") else 1


if __name__ == "__main__":
    raise SystemExit(main())
