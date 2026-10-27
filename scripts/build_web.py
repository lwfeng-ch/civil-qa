"""前端构建脚本。

原因：esbuild 在含中文的路径下会报 `winapi error #5`（读取源文件失败），
这是 Windows 上的已知限制。此脚本把前端源码镜像到 ASCII 临时目录构建，
再把 dist 拷回 web/dist，源码位置不变。

    python scripts/build_web.py
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "web"
TMP = Path(tempfile.gettempdir()) / "civilqa-web-build"

COPY = ["package.json", "vite.config.js", "index.html", "src"]


def sync() -> None:
    TMP.mkdir(parents=True, exist_ok=True)
    for name in COPY:
        src = SRC / name
        dst = TMP / name
        if not src.exists():
            continue
        if dst.exists():
            if dst.is_dir():
                shutil.rmtree(dst)
            else:
                dst.unlink()
        if src.is_dir():
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns("node_modules", "dist"))
        else:
            shutil.copy2(src, dst)

    # 复用前先校验关键入口：残留的不完整 node_modules 会让构建直接失败
    vite = TMP / "node_modules" / "vite" / "bin" / "vite.js"
    if not vite.exists():
        print("[1/3] 复制依赖到构建目录…")
        dst = TMP / "node_modules"
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(SRC / "node_modules", dst)
    else:
        print("[1/3] 复用已有依赖")


def build() -> None:
    vite = TMP / "node_modules" / "vite" / "bin" / "vite.js"
    if not vite.exists():
        sys.exit("未找到 vite，请先在 web/ 下执行 npm install")
    print("[2/3] 构建中…")
    proc = subprocess.run(
        ["node", str(vite), "build"],
        cwd=str(TMP),
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        sys.exit("构建失败")


def publish() -> None:
    out = SRC / "dist"
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(TMP / "dist", out)
    total = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    print(f"[3/3] 已输出 {out}（{total / 1024:.1f} KB）")


if __name__ == "__main__":
    if not SRC.exists():
        sys.exit("web/ 不存在")
    sync()
    build()
    publish()
