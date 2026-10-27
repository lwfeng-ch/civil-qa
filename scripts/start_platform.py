"""一键拉起：问答服务 + 监控平台（同一个进程、同一个端口）。

    python scripts/start_platform.py                 # 默认 127.0.0.1:8000
    python scripts/start_platform.py --port 8080
    python scripts/start_platform.py --build         # 先重建前端再启动
    python scripts/start_platform.py --ingest        # 语料索引缺失时自动建库
    python scripts/start_platform.py --offline       # 强制 BM25-only（断网演示）
    python scripts/start_platform.py --no-obs        # 关掉观测层，只跑问答

执行顺序（缺一步都会导致「打开了但看不到东西」）：
  1. 依赖自检   —— 缺 fastapi/uvicorn 时直接给出安装命令，而不是到启动阶段才报错
  2. 观测库     —— 不存在则建表；存在则只校验，不做结构性变更
  3. 语料索引   —— 缺失时提示 ingest（--ingest 则自动执行）
  4. 前端产物   —— 缺失或 --build 时调用 scripts/build_web.py
  5. 端口检查   —— 被占用时提前失败，避免 uvicorn 抛一堆栈
  6. 启动服务   —— 一个 uvicorn 同时承载 /api（问答）、/api/monitor（监控）与 SPA
"""
from __future__ import annotations

import argparse
import importlib
import os
import socket
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

REQUIRED = ("fastapi", "uvicorn", "httpx", "yaml", "jieba", "numpy")


def _setup_stdout() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:  # pragma: no cover
        pass


def step(n: int, total: int, text: str) -> None:
    print(f"[{n}/{total}] {text}")


def check_proxy_env() -> bool:
    """检查代理环境变量能否被 httpx 正常解析。

    放在依赖自检之后、任何出网调用之前：这个缺陷的表现是「所有模型端点都失败」，
    不在这里拦下来，排查方向就会被带到服务端去（2026-10-23 就因此误判过一次，
    把本机 no_proxy 问题当成 NVIDIA 服务端 500，整组消融数据作废）。
    """
    from app.net import proxy_env_problems, sanitize_proxy_env

    before = proxy_env_problems()
    if not before:
        print("      代理变量可正常解析")
        return True
    sanitize_proxy_env()
    after = proxy_env_problems()
    if after:
        print(f"      [!] 代理变量仍有无法解析的条目：{after}")
        print("          建议清空 no_proxy 后重试，否则所有出网调用都会在建连前失败")
        return True
    print(f"      [i] 已自动修正 no_proxy（移除 {before}），否则出网调用会全部失败")
    return True


def check_deps() -> bool:
    missing = []
    for name in REQUIRED:
        try:
            importlib.import_module(name)
        except ImportError:
            missing.append(name)
    if missing:
        print(f"[x] 缺少依赖: {', '.join(missing)}")
        print("    pip install -r requirements.txt")
        return False
    print(f"      依赖就绪（{', '.join(REQUIRED)}）")
    return True


def ensure_obs_db() -> Path | None:
    """建表或校验观测库。返回 None 表示观测层被关闭。"""
    from app.config import ROOT as CFG_ROOT, load_config

    cfg = load_config()
    if not cfg.observability.enabled:
        print("      观测层已关闭（observability.enabled=false 或 CIVIL_QA_OBS=0）")
        return None

    from app.observe.store import ObsStore

    path = Path(cfg.observability.db_path)
    if not path.is_absolute():
        path = CFG_ROOT / path
    existed = path.exists()
    store = ObsStore(path, max_body_chars=cfg.observability.max_body_chars,
                     record_payload=cfg.observability.record_payload)
    stats = store.stats()
    print(
        f"      {'已存在' if existed else '新建'} {path}"
        f"（{stats['counts']['obs_traces']} 链路 / {stats['counts']['obs_spans']} span）"
    )
    return path


def ensure_index(auto_ingest: bool) -> bool:
    from app.config import load_config

    cfg = load_config()
    need = [p for p in (cfg.index_path, cfg.bm25_path) if not p.exists()]
    if not need:
        print(f"      索引就绪（{cfg.corpus.index_dir}）")
        return True
    print(f"      [!] 缺少索引文件: {', '.join(p.name for p in need)}")
    if not auto_ingest:
        print("          执行 python -m app.cli ingest 建库，或本次加 --ingest 自动建库")
        return True  # 不阻断启动：服务仍可起来，只是检索为空
    print("      正在建库（首次含向量索引，可能需要数分钟）…")
    code = subprocess.call([sys.executable, "-m", "app.cli", "ingest"], cwd=str(ROOT))
    if code != 0:
        print("[x] 建库失败，请检查语料目录 data/raw/minfadian")
        return False
    return True


def ensure_web(build: bool) -> bool:
    dist = ROOT / "web" / "dist" / "index.html"
    if dist.exists() and not build:
        print("      前端产物就绪（web/dist）")
        return True
    if not build and not dist.exists():
        print("      [!] 缺少 web/dist，正在自动构建…")
    script = ROOT / "scripts" / "build_web.py"
    code = subprocess.call([sys.executable, str(script)], cwd=str(ROOT))
    if code != 0:
        print("[x] 前端构建失败：确认已在 web/ 下执行 npm install")
        return False
    return True


def port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def main(argv: list[str] | None = None) -> int:
    _setup_stdout()
    ap = argparse.ArgumentParser(description="一键启动问答服务与监控平台（同进程）")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--build", action="store_true", help="强制重建前端")
    ap.add_argument("--ingest", action="store_true", help="索引缺失时自动建库")
    ap.add_argument("--offline", action="store_true", help="关闭向量与精排（断网演示）")
    ap.add_argument("--no-obs", action="store_true", help="关闭观测层")
    ap.add_argument("--reload", action="store_true", help="代码变更自动重载（开发用）")
    args = ap.parse_args(argv)

    if args.offline:
        os.environ["CIVIL_QA_OFFLINE"] = "1"
        print("[i] 离线模式：向量检索与精排已关闭，仅 BM25 + 条号通道")
    if args.no_obs:
        os.environ["CIVIL_QA_OBS"] = "0"

    total = 5
    print("=" * 66)
    print(" 民法典智能问答 · 监控管理平台")
    print("=" * 66)

    step(1, total, "依赖自检")
    if not check_deps():
        return 2
    check_proxy_env()

    step(2, total, "观测库")
    ensure_obs_db()

    step(3, total, "语料索引")
    if not ensure_index(args.ingest):
        return 2

    step(4, total, "前端产物")
    if not ensure_web(args.build):
        return 2

    step(5, total, "端口检查")
    if not port_free(args.host, args.port):
        print(f"[x] {args.host}:{args.port} 已被占用，换端口：--port 8001")
        return 2
    print(f"      {args.host}:{args.port} 可用")

    base = f"http://{args.host}:{args.port}"
    print("-" * 66)
    print(f"  问答页      {base}/")
    print(f"  管理控制台  {base}/admin/dashboard")
    print(f"  监控平台    {base}/obs/overview")
    print(f"  接口文档    {base}/docs")
    print("-" * 66)
    print("  Ctrl+C 停止服务")
    print("=" * 66 + "\n")

    import uvicorn

    uvicorn.run(
        "app.api.server:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        reload_dirs=[str(ROOT / "app")] if args.reload else None,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
