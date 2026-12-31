"""离线验证 Render SSE 采集器的路径与就绪探针解析。"""

import json

from scripts import capture_render_sse


class _Response:
    status = 200
    headers = {"Content-Type": "application/json"}

    def __init__(self, payload: dict) -> None:
        self._body = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def read(self) -> bytes:
        return self._body


class _StreamResponse:
    status = 200
    headers = {"Content-Type": "text/event-stream; charset=utf-8"}

    def __init__(self, lines: list[bytes]) -> None:
        self._lines = iter(lines)

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def readline(self) -> bytes:
        return next(self._lines, b"")


def test_ready_reads_current_render_schema(monkeypatch) -> None:
    payload = {
        "ok": True,
        "degraded": False,
        "articles": 3154,
        "corpus_coverage": {
            "expected_laws": 24,
            "complete_laws": 24,
            "expected_articles": 3154,
        },
        "retrieval": {
            "vector_active": True,
            "rerank_active": True,
            "vector_backend": "onnx",
            "rerank_backend": "onnx",
        },
    }
    monkeypatch.setattr(
        capture_render_sse.urllib.request,
        "urlopen",
        lambda _request, timeout: _Response(payload),
    )

    ready = capture_render_sse._ready("https://example.invalid", 2)

    assert ready["http_status"] == 200
    assert ready["ok"] is True
    assert ready["laws"] == 24
    assert ready["articles"] == 3154
    assert ready["vector_active"] is True
    assert ready["rerank_backend"] == "onnx"


def test_default_output_path_is_ascii_and_system_temp() -> None:
    path = capture_render_sse._default_path(".json")
    assert path.parent == capture_render_sse.Path(capture_render_sse.tempfile.gettempdir())
    assert path.name.startswith("civilqa-render-sse-")
    assert path.suffix == ".json"
    assert path.name.isascii()


def test_capture_parses_result_and_done_frames(monkeypatch) -> None:
    lines = [
        b'data: {"type": "start"}\n',
        b"\n",
        (
            'data: {"type": "result", "data": {"status": "passed", '
            '"answer": "ok", "citations": [{"law": "民法典", '
            '"article_no": 733}]}}\n'
        ).encode("utf-8"),
        b"event: done\n",
        b"\n",
    ]
    monkeypatch.setattr(
        capture_render_sse.urllib.request,
        "urlopen",
        lambda _request, timeout: _StreamResponse(lines),
    )

    record = capture_render_sse.capture(
        "https://example.invalid",
        "房东不退押金怎么办？",
        2,
    )

    assert record["http_status"] == 200
    assert record["content_type"].startswith("text/event-stream")
    assert record["data_frames"] == 2
    assert record["first_data_at_s"] is not None
    assert record["done_at_s"] is not None
    assert record["result"]["status"] == "passed"
    assert record["result"]["answer_exists"] is True
    assert record["result"]["citation_count"] == 1
