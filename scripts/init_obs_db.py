"""观测库初始化脚本：建表、校验、清理。

    python scripts/init_obs_db.py              # 建表（幂等）+ 打印现状
    python scripts/init_obs_db.py --check      # 额外做一次完整性检查
    python scripts/init_obs_db.py --prune 30    # 清理 30 天前的观测数据
    python scripts/init_obs_db.py --reset --yes # 删除并重建（会清空观测数据）

作用范围只限「观测库」（默认 data/observability.db）：
  - 不动 data/sessions.db（会话正文是业务数据）
  - 不动 data/index/**（语料索引由 app.cli ingest 管理）

为什么单独一个脚本而不是让服务启动时自动建：
建表是「结构性变更」，应该是一次显式、可见、可回滚的操作；
服务启动只做轻量校验，避免某次手滑改坏 schema 后静默生成一个半成品库。
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.observe.store import SCHEMA_VERSION, ObsStore  # noqa: E402

EXPECTED_TABLES = ("obs_meta", "obs_traces", "obs_spans", "obs_events")
EXPECTED_INDEXES = (
    "idx_traces_started",
    "idx_traces_kind",
    "idx_traces_status",
    "idx_traces_session",
    "idx_spans_trace",
    "idx_spans_type",
    "idx_events_trace",
)


def _resolve_db(arg: str | None) -> Path:
    if arg:
        p = Path(arg)
        return p if p.is_absolute() else ROOT / p
    from app.config import load_config

    cfg = load_config()
    p = Path(cfg.observability.db_path)
    return p if p.is_absolute() else ROOT / p


def _setup_stdout() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:  # pragma: no cover
        pass


def _report(path: Path) -> int:
    store = ObsStore(path)
    stats = store.stats()
    print(f"观测库: {stats['path']}")
    print(f"大小: {stats['size_kb']} KB    schema_version: {stats['schema_version']}")
    print("表与行数:")
    for name in EXPECTED_TABLES:
        print(f"  {name:<12}{stats['counts'].get(name, 0):>8}")
    return 0


def _check(path: Path) -> int:
    conn = sqlite3.connect(path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        missing_t = [t for t in EXPECTED_TABLES if t not in tables]
        missing_i = [i for i in EXPECTED_INDEXES if i not in indexes]
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        conn.close()

    ok = not missing_t and not missing_i and integrity == "ok"
    print(f"完整性检查: {integrity}")
    print(f"缺失表: {missing_t or '无'}")
    print(f"缺失索引: {missing_i or '无'}")
    print("[✓] 库结构符合预期" if ok else "[x] 库结构不完整，可执行 --reset 重建")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    _setup_stdout()
    ap = argparse.ArgumentParser(description="初始化观测库（trace/span/event）")
    ap.add_argument("--db", default=None, help="观测库路径，默认取 config.yaml observability.db_path")
    ap.add_argument("--reset", action="store_true", help="删除现有观测库后重建（不可恢复）")
    ap.add_argument("--yes", action="store_true", help="确认执行破坏性操作（配合 --reset）")
    ap.add_argument("--check", action="store_true", help="校验表与索引是否齐全")
    ap.add_argument("--prune", type=float, default=None, metavar="DAYS", help="清理 N 天前的观测数据")
    ap.add_argument("--vacuum", action="store_true", help="清理后压缩数据库文件")
    ap.add_argument("--quiet", action="store_true", help="只输出错误")
    args = ap.parse_args(argv)

    path = _resolve_db(args.db)

    if args.reset:
        if not args.yes:
            print("[!] --reset 会删除观测库中的全部链路、span 与事件，且不可恢复。")
            print("    确认无误请追加 --yes：python scripts/init_obs_db.py --reset --yes")
            return 2
        for suffix in ("", "-wal", "-shm"):
            target = Path(str(path) + suffix)
            if target.exists():
                target.unlink()
        print(f"[!] 已删除 {path}")

    existed = path.exists()
    if args.quiet:
        ObsStore(path)
    else:
        _report(path)
    print(f"{'[✓] 已存在，结构已校验/补齐' if existed else '[✓] 新建完成'}  (schema v{SCHEMA_VERSION})")

    if args.check:
        code = _check(path)
        if code:
            return code

    if args.prune is not None:
        store = ObsStore(path)
        result = store.prune(days=args.prune, vacuum=args.vacuum)
        print(f"[✓] 清理完成：删除 {result['removed_traces']} 条链路（早于 {args.prune:g} 天）")
        if args.vacuum:
            print("[✓] 已执行 VACUUM")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
