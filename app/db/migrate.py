"""SQLite schema 版本管理。

为什么不用 Alembic：本项目的库只有几个 SQLite 文件，其中一个（语料库）可由
ingest 完全重建，Alembic 的版本链、分支合并、离线模式都超出需要。
但「无版本」的代价是真实的：改表只能靠人记，升级客户环境时无处下手。

约定：
  - 版本号存 `PRAGMA user_version`（SQLite 内建，不额外建表）
  - 每个库的迁移是「从 v1 起的累积列表」；v1 必须全部是
    `CREATE ... IF NOT EXISTS`，于是「已有数据、但没有版本号」的老库
    跑 v1 是 no-op，随后由 v2 补增量列——这是存量兼容的关键
  - 每步在 `BEGIN IMMEDIATE` 事务里执行，失败整步回滚
  - 库版本高于代码支持版本时直接报错：那是回退了程序，
    继续跑会用旧代码写新结构，比拒绝启动危险得多
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Callable, Sequence

Migration = tuple[int, "str | Sequence[str] | Callable[[sqlite3.Connection], None]"]


class SchemaError(RuntimeError):
    """schema 版本或迁移过程不合法。"""


def split_sql(script: str) -> list[str]:
    """把 SQL 脚本拆成单条语句。

    用 sqlite3.complete_statement 判断语句边界，而不是简单 split(';')：
    将来某条 DDL 里出现含分号的字符串字面量时，后者会把它拆坏。
    """
    stmts: list[str] = []
    buf = ""
    for line in script.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            if buf.strip():
                stmts.append(buf.strip())
            buf = ""
    if buf.strip():
        stmts.append(buf.strip())
    return stmts


def schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0]) if row else 0


def _set_schema_version(conn: sqlite3.Connection, version: int) -> None:
    # PRAGMA 不支持参数绑定，版本号是内部整数，不存在注入面
    conn.execute(f"PRAGMA user_version = {int(version)}")


def _has_tables(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()
    return bool(row and row[0])


def _backup(conn: sqlite3.Connection, target: Path) -> Path:
    """用 SQLite 的 backup API 复制，而不是 shutil.copy。

    WAL 模式下主文件可能不含最新事务，直接拷文件会得到一个「看起来完整、
    实际少了最后几条」的备份——这种备份在需要它的时候才发现没用。
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    dst = sqlite3.connect(target)
    try:
        conn.backup(dst)
    finally:
        dst.close()
    return target


def migrate(
    conn: sqlite3.Connection,
    name: str,
    migrations: Sequence[Migration],
    backup_dir: Path | None = None,
) -> int:
    """把库升到 migrations 声明的最高版本，返回最终版本号。

    name 只用于错误信息与备份文件名，便于在多库场景定位是哪一个库出了问题。
    """
    if not migrations:
        return schema_version(conn)

    versions = [v for v, _ in migrations]
    if versions != sorted(versions) or len(set(versions)) != len(versions):
        raise SchemaError(f"{name}: 迁移版本号必须严格递增且不重复，当前为 {versions}")

    latest = versions[-1]
    cur = schema_version(conn)
    if cur > latest:
        raise SchemaError(
            f"{name}: 库的 schema 版本为 v{cur}，高于本程序支持的 v{latest}。"
            "通常是用旧版本程序打开了新版本创建的库，请升级程序或恢复对应版本的备份。"
        )

    if backup_dir is not None and cur < latest and _has_tables(conn):
        stamp = time.strftime("%Y%m%d-%H%M%S")
        _backup(conn, Path(backup_dir) / f"{name}.v{cur}.{stamp}.bak")

    for version, action in migrations:
        if version <= cur:
            continue
        conn.execute("BEGIN IMMEDIATE")
        try:
            # 事务内重读：两个进程同时首启时，先到的那个已经升过了
            if version <= schema_version(conn):
                conn.execute("COMMIT")
                continue
            if callable(action):
                action(conn)
            else:
                for stmt in split_sql(action) if isinstance(action, str) else action:
                    conn.execute(stmt)
            _set_schema_version(conn, version)
            conn.execute("COMMIT")
        except Exception as exc:  # noqa: BLE001 任何失败都必须回滚到本步之前
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise SchemaError(f"{name}: 升级到 v{version} 失败，已回滚：{exc}") from exc
        cur = version

    return cur
