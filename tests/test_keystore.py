# -*- coding: utf-8 -*-
"""per-user 密钥存储：加密落库、只写不读明、跨用户不可取用。

背景：用户明确要求「需要考虑后期多用户使用的问题」。所以本文件的核心不是「功能能用」，
而是**隔离能不能守住**——三条必须成立的断言：

  1. 用户 A 的 key，用户 B 查不到（SQL 层过滤）；
  2. 即使把 A 的密文整行复制到 B 的行上，解密也失败（AAD 绑 user_id）；
  3. 对外接口（`list_for_user` / `to_public`）永不返回明文或密文。

另外守住「主密钥缺失时整体关闭，不降级为明文」——这是安全底线，
不能因为「想让它跑起来」而退化成明文存储。
"""
from __future__ import annotations

import base64
import os
import sqlite3

import pytest

from app.auth import keystore as K


@pytest.fixture()
def secret_env() -> dict[str, str]:
    return {K.SECRET_ENV: K.generate_secret_key()}


@pytest.fixture()
def conn() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript(K.SCHEMA_V2)
    return c


@pytest.fixture()
def store(conn: sqlite3.Connection, secret_env: dict[str, str]) -> K.UserKeyStore:
    return K.UserKeyStore(conn, env=secret_env)


# ---------------------------------------------------------------- 主密钥


def test_generate_secret_key_is_32_bytes_base64() -> None:
    raw = K.generate_secret_key()
    assert len(base64.b64decode(raw)) == 32


def test_missing_secret_disables_feature() -> None:
    """主密钥缺失时功能不可用，且不抛未捕获异常。"""
    assert K.available({}) is False
    assert K.available({K.SECRET_ENV: "not-base64!!"}) is False


def test_missing_secret_raises_not_silently_stores_plain() -> None:
    """安全底线：缺主密钥必须报错，绝不降级为明文。"""
    with pytest.raises(K.KeyStoreError):
        K.encrypt_key("sk-abc", user_id=1, provider="google", env={})


def test_wrong_length_secret_rejected() -> None:
    short = base64.b64encode(b"short").decode()
    with pytest.raises(K.KeyStoreError):
        K.encrypt_key("sk", user_id=1, provider="x", env={K.SECRET_ENV: short})


# ---------------------------------------------------------------- 往返


def test_upsert_and_get_roundtrip(store: K.UserKeyStore) -> None:
    store.upsert(user_id=1, provider="google", model="gemini-4-hydrogen",
                 api_key="sk-google-123", base_url="https://x/v1", api_style="gemini")
    assert store.get_key(user_id=1, provider="google", model="gemini-4-hydrogen") == "sk-google-123"


def test_upsert_overwrites_same_provider_and_model(store: K.UserKeyStore) -> None:
    store.upsert(user_id=1, provider="google", model="m", api_key="old", base_url="https://x/v1")
    store.upsert(user_id=1, provider="google", model="m", api_key="new", base_url="https://x/v1")
    assert store.get_key(user_id=1, provider="google", model="m") == "new"
    # 同 provider 同模型只留一条，不产生重复
    assert len(store.list_for_user(1)) == 1


def test_delete(store: K.UserKeyStore) -> None:
    store.upsert(user_id=1, provider="google", model="m", api_key="k", base_url="https://x/v1")
    assert store.delete(user_id=1, provider="google", model="m") is True
    assert store.get_key(user_id=1, provider="google", model="m") is None
    assert store.delete(user_id=1, provider="google", model="m") is False


def test_openai_style_requires_base_url(store: K.UserKeyStore) -> None:
    with pytest.raises(K.KeyStoreError):
        store.upsert(user_id=1, provider="custom", model="m", api_key="k", api_style="openai")


def test_invalid_api_style_rejected(store: K.UserKeyStore) -> None:
    with pytest.raises(K.KeyStoreError):
        store.upsert(user_id=1, provider="x", model="m", api_key="k", api_style="grpc")


# ---------------------------------------------------------------- 隔离（核心）


def test_user_cannot_read_another_users_key(store: K.UserKeyStore) -> None:
    """SQL 层必须按 user_id 过滤。"""
    store.upsert(user_id=1, provider="google", model="m", api_key="k-of-user-1", base_url="https://x/v1")
    assert store.get_key(user_id=2, provider="google", model="m") is None
    assert store.list_for_user(2) == []


def test_override_is_user_scoped(store: K.UserKeyStore) -> None:
    store.upsert(user_id=1, provider="google", model="m", api_key="k1", base_url="https://x/v1")
    assert store.get_override(user_id=1, provider="google", model="m") is not None
    assert store.get_override(user_id=2, provider="google", model="m") is None


def test_row_swap_attack_fails(conn: sqlite3.Connection, secret_env: dict[str, str]) -> None:
    """把 A 的密文整行复制到 B 的行上，解密必须失败（AAD 绑 user_id）。

    这是最容易漏的一条：只靠 SQL 的 user_id 过滤是不够的，
    因为攻击者（或运维误操作）可以直接改数据库。
    """
    store = K.UserKeyStore(conn, env=secret_env)
    store.upsert(user_id=1, provider="google", model="m", api_key="secret-of-1", base_url="https://x/v1")
    store.upsert(user_id=2, provider="google", model="m", api_key="secret-of-2", base_url="https://x/v1")

    row = conn.execute(
        "SELECT key_cipher, key_nonce FROM user_provider_keys WHERE user_id=1"
    ).fetchone()
    # 模拟行替换：把用户 1 的密文写到用户 2 的行上
    with conn:
        conn.execute(
            "UPDATE user_provider_keys SET key_cipher=?, key_nonce=? WHERE user_id=2",
            (row["key_cipher"], row["key_nonce"]),
        )
    with pytest.raises(K.KeyStoreError, match="不匹配|越权"):
        store.get_key(user_id=2, provider="google", model="m")


def test_provider_is_part_of_aad(store: K.UserKeyStore, conn: sqlite3.Connection) -> None:
    """跨 provider 取用也应失败（AAD 含 provider）。"""
    store.upsert(user_id=1, provider="google", model="m", api_key="kg", base_url="https://x/v1")
    row = conn.execute(
        "SELECT key_cipher, key_nonce FROM user_provider_keys WHERE provider='google'"
    ).fetchone()
    with pytest.raises(K.KeyStoreError):
        K.decrypt_key(row["key_cipher"], row["key_nonce"], user_id=1, provider="nvidia",
                      env={K.SECRET_ENV: os.environ.get(K.SECRET_ENV, "")}
                      if os.environ.get(K.SECRET_ENV) else {K.SECRET_ENV: K.generate_secret_key()})


# ---------------------------------------------------------------- 不外泄


def test_public_view_has_no_secret(store: K.UserKeyStore) -> None:
    store.upsert(user_id=1, provider="google", model="m", api_key="super-secret", base_url="https://x/v1")
    recs = store.list_for_user(1)
    assert len(recs) == 1
    pub = recs[0].to_public()
    assert pub["key_set"] is True
    blob = repr(pub)
    assert "super-secret" not in blob, "公开视图泄漏了明文"
    # 也不得泄漏密文
    for v in pub.values():
        assert not isinstance(v, (bytes, bytearray))


def test_ciphertext_is_not_plaintext(store: K.UserKeyStore, conn: sqlite3.Connection) -> None:
    """落库的必须是密文：数据库里直接 grep 不到明文。"""
    store.upsert(user_id=1, provider="google", model="m", api_key="PLAINTEXT-MARKER", base_url="https://x/v1")
    row = conn.execute("SELECT key_cipher FROM user_provider_keys").fetchone()
    assert b"PLAINTEXT-MARKER" not in bytes(row["key_cipher"])


def test_same_key_encrypts_differently_each_time(store: K.UserKeyStore, conn: sqlite3.Connection) -> None:
    """随机 nonce：同一明文两次加密的密文必须不同。"""
    c1, n1 = K.encrypt_key("same-key", user_id=1, provider="p", env={K.SECRET_ENV: K.generate_secret_key()})
    c2, n2 = K.encrypt_key("same-key", user_id=1, provider="p", env={K.SECRET_ENV: K.generate_secret_key()})
    assert c1 != c2 and n1 != n2


def test_empty_key_rejected(store: K.UserKeyStore) -> None:
    with pytest.raises(K.KeyStoreError):
        store.upsert(user_id=1, provider="google", model="m", api_key="   ", base_url="https://x/v1")


# ---------------------------------------------------------------- 连接形态


def test_accepts_plain_connection(conn: sqlite3.Connection, secret_env: dict[str, str]) -> None:
    """传 sqlite3.Connection 时必须按连接用，不能误判成工厂。

    为什么会误判：`sqlite3.Connection` 实例**本身是 callable**（`conn(...)` 是
    `conn.cursor()` 的快捷方式），所以不能用 `callable()` 区分工厂与连接。
    2026-11-15 实测踩到：加上工厂支持后，所有传连接的既有调用全部抛
    `TypeError: function takes exactly 1 argument`。
    """
    s = K.UserKeyStore(conn, env=secret_env)
    s.upsert(user_id=1, provider="p", model="m", api_key="k", base_url="https://x/v1")
    assert s.get_key(user_id=1, provider="p", model="m") == "k"


def test_accepts_connection_factory(tmp_path, secret_env: dict[str, str]) -> None:
    """传工厂时必须每次现开现关——FastAPI 把同步端点丢线程池，
    复用同一连接会抛 ProgrammingError（sqlite 线程亲和性）。"""
    db = tmp_path / "k.db"

    def factory() -> sqlite3.Connection:
        c = sqlite3.connect(str(db))
        c.row_factory = sqlite3.Row
        return c

    with factory() as c:
        c.executescript(K.SCHEMA_V2)

    s = K.UserKeyStore(factory, env=secret_env)
    s.upsert(user_id=1, provider="p", model="m", api_key="k", base_url="https://x/v1")
    assert s.get_key(user_id=1, provider="p", model="m") == "k"
    assert len(s.list_for_user(1)) == 1
