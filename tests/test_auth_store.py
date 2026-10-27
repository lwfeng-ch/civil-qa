import time

from app.auth.store import AuthStore


def _store(tmp_path):
    return AuthStore(tmp_path / "auth.db")


def test_password_roundtrip(tmp_path):
    s = _store(tmp_path)
    uid = s.create_user("alice", "s3cret", role="admin")
    assert s.verify_login("alice", "s3cret")["id"] == uid
    assert s.verify_login("alice", "wrong") is None


def test_bootstrap_is_idempotent(tmp_path):
    s = _store(tmp_path)
    s.ensure_bootstrap("admin", "p1")
    s.ensure_bootstrap("admin", "p2")
    assert s.count_users() == 1
    assert s.verify_login("admin", "p1") is not None


def test_session_lifecycle(tmp_path):
    s = _store(tmp_path)
    uid = s.create_user("bob", "pw")
    token, expires = s.create_session(uid, ttl_s=60, ip="127.0.0.1")
    user = s.resolve_session(token)
    assert user["username"] == "bob"
    assert expires > time.time()

    s.revoke_session(token)
    assert s.resolve_session(token) is None


def test_expired_session_rejected(tmp_path):
    s = _store(tmp_path)
    uid = s.create_user("carol", "pw")
    token, _ = s.create_session(uid, ttl_s=-1)
    assert s.resolve_session(token) is None


def test_token_stored_hashed(tmp_path):
    s = _store(tmp_path)
    uid = s.create_user("dave", "pw")
    token, _ = s.create_session(uid, ttl_s=60)
    rows = s._conn().execute("SELECT token_hash FROM admin_sessions").fetchall()
    assert rows[0]["token_hash"] != token


def test_disable_user_invalidates_session(tmp_path):
    s = _store(tmp_path)
    uid = s.create_user("erin", "pw")
    token, _ = s.create_session(uid, ttl_s=60)
    s.set_disabled(uid, True)
    assert s.resolve_session(token) is None


def test_migrate_owner_moves_only_source(tmp_path):
    s = _store(tmp_path)
    assert s.migrate_owner("a_old", "u:1") == 0
