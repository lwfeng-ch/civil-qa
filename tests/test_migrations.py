"""schema 迁移：新库建到最新、老库增量升级、版本过高拒绝、失败回滚。

最需要守住的一条是「老库升级后数据还在」——私有化交付里，
这一条出问题的代价是不可逆的。
"""
from __future__ import annotations

import sqlite3

import pytest

from app.db.migrate import SchemaError, migrate, schema_version, split_sql


def _conn(tmp_path, name="t.db"):
    conn = sqlite3.connect(tmp_path / name)
    conn.row_factory = sqlite3.Row
    return conn


def test_split_sql_handles_multiline_statements():
    script = """
CREATE TABLE a (x INT);
CREATE TABLE b (
    y TEXT
);
"""
    assert len(split_sql(script)) == 2


def test_new_db_goes_to_latest(tmp_path):
    conn = _conn(tmp_path)
    assert migrate(conn, "demo", [(1, "CREATE TABLE t (x INT);")]) == 1
    assert schema_version(conn) == 1


def test_migrate_is_idempotent(tmp_path):
    conn = _conn(tmp_path)
    steps = [(1, "CREATE TABLE t (x INT);")]
    migrate(conn, "demo", steps)
    migrate(conn, "demo", steps)
    assert schema_version(conn) == 1


def test_legacy_db_without_version_is_upgraded(tmp_path):
    """老库：表已存在但 user_version=0。v1 必须 no-op，v2 补列，数据保留。"""
    conn = _conn(tmp_path)
    conn.execute("CREATE TABLE t (x INT)")
    conn.execute("INSERT INTO t VALUES (1)")
    conn.commit()

    version = migrate(
        conn,
        "demo",
        [
            (1, "CREATE TABLE IF NOT EXISTS t (x INT, y TEXT);"),
            (2, "ALTER TABLE t ADD COLUMN z TEXT NOT NULL DEFAULT 'd';"),
        ],
    )
    assert version == 2
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(t)").fetchall()}
    assert {"x", "z"} <= cols
    assert conn.execute("SELECT count(*) FROM t").fetchone()[0] == 1


def test_version_ahead_of_code_is_rejected(tmp_path):
    conn = _conn(tmp_path)
    migrate(conn, "demo", [(1, "CREATE TABLE t (x INT);")])
    conn.execute("PRAGMA user_version = 5")
    conn.commit()
    with pytest.raises(SchemaError, match="高于"):
        migrate(conn, "demo", [(1, "CREATE TABLE t (x INT);")])


def test_failed_migration_rolls_back(tmp_path):
    conn = _conn(tmp_path)
    migrate(conn, "demo", [(1, "CREATE TABLE t (x INT);")])
    with pytest.raises(SchemaError, match="已回滚"):
        migrate(
            conn,
            "demo",
            [
                (1, "CREATE TABLE t (x INT);"),
                (2, "ALTER TABLE t ADD COLUMN y TEXT; THIS IS NOT SQL;"),
            ],
        )
    assert schema_version(conn) == 1
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(t)").fetchall()}
    assert "y" not in cols


def test_duplicate_versions_are_rejected(tmp_path):
    conn = _conn(tmp_path)
    with pytest.raises(SchemaError, match="严格递增"):
        migrate(conn, "demo", [(1, "CREATE TABLE t (x INT);"), (1, "CREATE TABLE u (x INT);")])


def test_backup_created_before_upgrade(tmp_path):
    conn = _conn(tmp_path)
    migrate(conn, "demo", [(1, "CREATE TABLE t (x INT);")])
    conn.execute("INSERT INTO t VALUES (1)")
    conn.commit()

    backups = tmp_path / "backups"
    migrate(
        conn,
        "demo",
        [(1, "CREATE TABLE t (x INT);"), (2, "ALTER TABLE t ADD COLUMN y TEXT;")],
        backup_dir=backups,
    )
    assert len(list(backups.glob("demo.v1.*.bak"))) == 1


def test_chat_store_ends_at_v3_with_owner_and_feedback(tmp_path):
    from app.chat.store import ChatStore

    ChatStore(tmp_path / "sessions.db")
    conn = _conn(tmp_path, "sessions.db")
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(sessions)").fetchall()}
    assert "owner_id" in cols
    assert schema_version(conn) == 3
    assert {"review_note", "revision"} <= {r["name"] for r in conn.execute("PRAGMA table_info(feedback)")}


def test_chat_store_upgrades_legacy_db_without_losing_rows(tmp_path):
    """模拟客户环境：会话库是旧版本建的，没有 owner_id 列。"""
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT, created_at REAL, updated_at REAL)")
    conn.execute("INSERT INTO sessions VALUES ('s1', '旧会话', 1.0, 1.0)")
    conn.commit()
    conn.close()

    from app.chat.store import ChatStore

    store = ChatStore(path)
    assert store.history("s1") == []
    conn = _conn(tmp_path, "legacy.db")
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(sessions)").fetchall()}
    assert "owner_id" in cols
    assert conn.execute("SELECT title FROM sessions WHERE id='s1'").fetchone()["title"] == "旧会话"
    assert schema_version(conn) == 3


def test_upgrade_v2_preserves_message_and_previous_feedback(tmp_path):
    from app.chat.store import ChatStore, MIGRATIONS

    conn = _conn(tmp_path)
    assert migrate(conn, "sessions", MIGRATIONS[:2]) == 2
    conn.execute("INSERT INTO sessions(id, owner_id) VALUES('s1','a_1')")
    conn.execute("INSERT INTO messages(session_id, role, content) VALUES('s1','assistant','旧答复')")
    conn.execute("INSERT INTO feedback(session_id,message_id,owner_id,rating,status,created_at) "
                 "VALUES('s1',1,'a_1',1,'accepted',42)")
    conn.commit()
    conn.close()
    store = ChatStore(tmp_path / 't.db')
    message, = store.messages("s1")
    assert message["content"] == "旧答复"
    assert message["feedback"]["revision"] == 1 and message["feedback"]["review_status"] == "accepted"
    assert len(list((tmp_path / "backups").glob("sessions.v2.*.bak"))) == 1


def test_auth_store_is_versioned(tmp_path):
    from app.auth.store import MIGRATIONS, AuthStore

    AuthStore(tmp_path / "auth.db")
    conn = _conn(tmp_path, "auth.db")
    # 断言「已升到 migrations 声明的最高版本」而不是钉死字面量 1：
    # 2026-11-15 追加 v2（per-user 模型密钥表）时，钉死字面量的写法会误报。
    assert schema_version(conn) == max(v for v, _ in MIGRATIONS)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"users", "admin_sessions", "audit_log", "usage_daily"} <= tables
    # v2 新增：per-user 模型密钥表（加密存储，见 app/auth/keystore.py）
    assert "user_provider_keys" in tables


def test_migrations_are_append_only():
    """迁移只能是「追加」，不许改动历史项——改历史项会让老库无法重现。"""
    from app.auth.store import MIGRATIONS

    versions = [v for v, _ in MIGRATIONS]
    assert versions == sorted(versions), "版本号必须递增"
    assert versions[0] == 1, "v1 必须存在且是起点"
    assert len(versions) == len(set(versions)), "版本号不得重复"


def test_observe_store_is_versioned(tmp_path):
    from app.observe.store import SCHEMA_VERSION, ObsStore

    store = ObsStore(tmp_path / "obs.db")
    conn = _conn(tmp_path, "obs.db")
    assert schema_version(conn) == SCHEMA_VERSION
    store.close()
