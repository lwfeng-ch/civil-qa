"""Launch the workbench in an isolated source copy for offline UI acceptance."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace


def _offline_app(root):
    for name in tuple(os.environ):
        if name.startswith(("CIVIL_QA_", "NVIDIA_", "GEMINI_")):
            del os.environ[name]
    password = secrets.token_urlsafe(20)
    os.environ.update(
        CIVIL_QA_OFFLINE="1",
        CIVIL_QA_PROVIDER="fake",
        CIVIL_QA_OBS="0",
        CIVIL_QA_GUARD="0",
        CIVIL_QA_ADMIN_PASSWORD=password,
        CIVIL_QA_TRACE_DIR=str(root / "traces"),
    )
    for kind in ("AUTH", "SESSIONS", "OBS", "EVAL"):
        os.environ[f"CIVIL_QA_{kind}_DB"] = str(root / (kind.lower() + ".db"))
    from app import config

    config._load_dotenv = lambda: None
    from app.auth.keystore import SECRET_ENV, generate_secret_key

    os.environ[SECRET_ENV] = generate_secret_key()
    from app.api.server import app
    from app import eval_analysis, eval_worker
    from app.api import runtime
    from app.eval_analysis import DEFAULT_MODEL
    from app.loop.providers import NVIDIA_BASE

    # Windows asyncio builds its wake-up socketpair via a loopback connection.
    def local_only(connect):
        def checked(sock, address):
            if isinstance(address, tuple) and address[0] in ('127.0.0.1', '::1'):
                return connect(sock, address)
            raise OSError('offline acceptance forbids outgoing connections')
        return checked

    def denied(*args, **kwargs):
        raise OSError('offline acceptance forbids DNS')

    socket.socket.connect = local_only(socket.socket.connect)
    socket.socket.connect_ex = local_only(socket.socket.connect_ex)
    socket.getaddrinfo = denied
    eval_analysis.public_address = lambda _: "192.0.2.1"
    os.environ["NVIDIA_API_KEY"] = "offline-credential"
    llm = runtime.cfg().llm
    llm.model = DEFAULT_MODEL
    llm.base_url = NVIDIA_BASE
    llm.api_style = "openai"
    attempts = 0

    def send(target, prompt):
        nonlocal attempts
        if prompt == "请只回答 OK":
            return "OK"
        attempts += 1
        if attempts == 2:
            raise TimeoutError()
        return json.dumps(
            dict(conclusion="离线联验模拟内容", losses="请检查待复核样例", suggestions="对照引用和必含要点")
        )

    def run(question, on_event, history=None, **kwargs):
        from app.retrieval.understanding import analyze_with_history

        time.sleep(0.25)
        for i, kind in enumerate(("start", "intent", "search", "evidence_delta", "decision", "verify", "final")):
            fields = dict(tool="submit_answer", new=1, query=question[:30], status="passed")
            if kind == "intent":
                fields = analyze_with_history(question, history).to_dict()
            elif kind == "verify":
                fields = dict(status="pass")
            on_event(dict(seq=i + 1, ts=i / 30, event=kind, **fields))
        return SimpleNamespace(
            answer="离线演示回答，不作法律结论。",
            status="passed",
            citations=[],
            checks=[],
            rounds=1,
            tokens=45,
            elapsed_s=0.25,
        )

    eval_analysis.send = send
    eval_worker.Retriever = lambda cfg: object()
    eval_worker.Engine = lambda *args, **kwargs: SimpleNamespace(run=run)
    return app, password


def main():
    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1", choices=["127.0.0.1"])
    parser.add_argument("--port", type=int, default=8011, choices=[8011])
    args = parser.parse_args()
    temp = Path(__file__).resolve().parent / "_tmp"
    temp.mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="eval-ui-", dir=temp))
    app, password = _offline_app(root)
    password_file = root / "admin-password.txt"
    fd = os.open(password_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(password)
        print("隔离联验用户 admin 的临时口令文件", password_file, flush=True)
        uvicorn.run(app, host=args.host, port=args.port, access_log=False)
    finally:
        password_file.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
