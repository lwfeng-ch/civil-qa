"""per-user 模型密钥存储（加密落库，只写不读明）。

为什么需要
----------
系统支持的模型供应商不止一个（NVIDIA / Google / 用户自定义 OpenAI 兼容端点），
**后期是多用户场景**：用户 A 填的 key 绝不能被用户 B 用上。因此密钥不能放：

    - 进程级全局变量   → 多用户下退化成全局共享，属越权使用他人额度
    - config.yaml      → 该文件在版本库里，且无法表达「每人一份」
    - 只读 .env        → .env 是服务级配置，无法 per-user

设计要点
--------
1. **可逆加密**：API key 必须还原成明文才能调上游，所以不能用 `hash_password`
   那种单向 scrypt。这里用 AES-256-GCM。
2. **AAD 绑定身份**：加密时把 `{user_id}:{provider}` 作为附加认证数据（AAD）。
   这样即使有人把 A 的密文整行复制到 B 的行上，解密也会失败——防「行替换攻击」。
3. **主密钥只从环境变量来**：`CIVIL_QA_SECRET_KEY`（32 字节 base64）。
   缺失时本模块**整体关闭**（`available()` 返回 False），**绝不降级为明文存储**。
4. **只写不读明**：对外接口只暴露 `key_set: bool` 与末 4 位提示，
   任何函数都不返回明文 except `get_key()` —— 后者只在装配 driver 的那一瞬时被调用。

与现有迁移机制的关系
--------------------
`app/auth/store.py` 的 `MIGRATIONS = [(1, SCHEMA)]` 是**可追加**的版本化迁移
（原注释：「新增结构改动时在末尾追加 (2, ...)，不要修改 v1」）。本模块的表由
`SCHEMA_V2` 定义，由 `store.py` 追加注册，不新建迁移体系。
"""
from __future__ import annotations

import base64
import binascii
import os
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

SECRET_ENV = "CIVIL_QA_SECRET_KEY"

#: 主密钥必须是 32 字节（AES-256）。base64 编码后约 44 字符。
KEY_BYTES = 32
NONCE_BYTES = 12

#: 允许的 api_style。`openai` = OpenAI 兼容 chat/completions（覆盖 DeepSeek/通义/vLLM/
#: OpenRouter 等）；`gemini` = Google Interactions API。
API_STYLES = ("openai", "gemini")

SCHEMA_V2 = """
CREATE TABLE IF NOT EXISTS user_provider_keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    provider TEXT NOT NULL,
    base_url TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL,
    api_style TEXT NOT NULL DEFAULT 'openai',
    key_cipher BLOB NOT NULL,
    key_nonce BLOB NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(user_id, provider, model)
);
CREATE INDEX IF NOT EXISTS idx_upk_user ON user_provider_keys(user_id);
"""


class KeyStoreError(RuntimeError):
    """密钥存储不可用或操作失败。调用方应显式报错，而不是静默降级成明文。"""


@dataclass(frozen=True)
class KeyRecord:
    """对外可见的密钥元信息——**不含明文，也不含密文**。"""

    provider: str
    model: str
    base_url: str
    api_style: str
    updated_at: float

    def to_public(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "base_url": self.base_url,
            "api_style": self.api_style,
            "updated_at": self.updated_at,
            # 只暴露「是否已配置」，绝不返回任何可用于鉴权的信息
            "key_set": True,
        }


def _master_key(env: dict[str, str] | None = None) -> bytes:
    """从环境变量取主密钥。缺失/格式错一律抛错，不降级。"""
    src = os.environ if env is None else env
    raw = str(src.get(SECRET_ENV, "")).strip()
    if not raw:
        raise KeyStoreError(
            f"未配置 {SECRET_ENV}（32 字节 base64）。"
            "该变量是多用户密钥存储的必需项；缺失时此功能整体关闭，不会降级为明文存储。"
        )
    try:
        key = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as e:
        raise KeyStoreError(f"{SECRET_ENV} 不是合法 base64：{e}") from e
    if len(key) != KEY_BYTES:
        raise KeyStoreError(f"{SECRET_ENV} 解码后必须 {KEY_BYTES} 字节，实际 {len(key)} 字节")
    return key


def available(env: dict[str, str] | None = None) -> bool:
    """功能是否可用。不可用时上层应关闭相关 UI，而不是报 500。"""
    try:
        _master_key(env)
        return True
    except KeyStoreError:
        return False


def _aad(user_id: int, provider: str) -> bytes:
    """附加认证数据：把密文与 (user_id, provider) 绑定，防行替换。"""
    return f"{int(user_id)}:{provider}".encode()


def encrypt_key(api_key: str, *, user_id: int, provider: str,
                env: dict[str, str] | None = None) -> tuple[bytes, bytes]:
    """加密一条 key，返回 `(cipher, nonce)`。"""
    if not api_key or not api_key.strip():
        raise KeyStoreError("api_key 不能为空")
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    key = _master_key(env)
    nonce = os.urandom(NONCE_BYTES)
    cipher = AESGCM(key).encrypt(nonce, api_key.strip().encode("utf-8"), _aad(user_id, provider))
    return cipher, nonce


def decrypt_key(cipher: bytes, nonce: bytes, *, user_id: int, provider: str,
                env: dict[str, str] | None = None) -> str:
    """解密。AAD 不匹配（跨用户/跨 provider 取用）会抛 `KeyStoreError`。"""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    key = _master_key(env)
    try:
        plain = AESGCM(key).decrypt(nonce, cipher, _aad(user_id, provider))
    except InvalidTag as e:
        raise KeyStoreError("密钥解密失败：密文与用户/供应商不匹配（疑似越权取用）") from e
    return plain.decode("utf-8")


class UserKeyStore:
    """`user_provider_keys` 的读写封装。所有查询都强制带 `user_id`。

    线程安全说明
    ------------
    sqlite3 连接默认**有线程亲和性**（`check_same_thread=True`），而 FastAPI 会把同步
    端点丢到线程池执行——同一连接跨线程使用会抛 `ProgrammingError`。2026-11-15 实测
    踩到过（开发时直接传 `sqlite3.connect(...)` 的默认连接，测试报 thread id 不匹配）。

    这里不改连接的 `check_same_thread`（那是全局放宽，影响其他调用方），而是：
      - 若传入的是**可调用对象**（连接工厂），每次操作现开现关，天然跨线程安全；
      - 若传入的是连接对象，就按原样使用，并在首次跨线程失败时给出明确提示。
    `app/api/models.py` 走的是工厂路径（复用 `AuthStore._conn`），所以生产是安全的。
    """

    def __init__(self, conn, env: dict[str, str] | None = None) -> None:
        #: 可以是 sqlite3.Connection，也可以是 `() -> Connection` 的工厂。
        #: 注意：`sqlite3.Connection` 实例**本身也 callable**（`conn(...)` 是快捷 cursor），
        #: 所以不能用 `callable()` 判定工厂——必须显式排除 Connection 类型。
        import sqlite3 as _sqlite3

        if callable(conn) and not isinstance(conn, _sqlite3.Connection):
            self._conn_factory = conn
            self._conn_direct = None
        else:
            self._conn_factory = None
            self._conn_direct = conn
        self._env = env

    @contextmanager
    def _cursor(self):
        """取一个可用连接；工厂则现开现关，避免跨线程复用。"""
        if self._conn_factory is not None:
            c = self._conn_factory()
            try:
                yield c
            finally:
                c.close()
        else:
            yield self._conn_direct

    # ---------------------------- 写 ----------------------------

    def upsert(self, *, user_id: int, provider: str, model: str, api_key: str,
               base_url: str = "", api_style: str = "openai") -> KeyRecord:
        if api_style not in API_STYLES:
            raise KeyStoreError(f"api_style 必须是 {API_STYLES} 之一，收到 {api_style!r}")
        if api_style == "openai" and not base_url.strip():
            # 自定义 OpenAI 兼容端点必须有 base_url；内置预设由调用方填入默认值
            raise KeyStoreError("api_style=openai 时必须提供 base_url")
        cipher, nonce = encrypt_key(api_key, user_id=user_id, provider=provider, env=self._env)
        now = time.time()
        with self._cursor() as conn, conn:
            conn.execute(
                """
                INSERT INTO user_provider_keys
                    (user_id, provider, base_url, model, api_style, key_cipher, key_nonce,
                     created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(user_id, provider, model) DO UPDATE SET
                    base_url=excluded.base_url,
                    api_style=excluded.api_style,
                    key_cipher=excluded.key_cipher,
                    key_nonce=excluded.key_nonce,
                    updated_at=excluded.updated_at
                """,
                (int(user_id), provider, base_url.strip(), model.strip(), api_style,
                 cipher, nonce, now, now),
            )
        return KeyRecord(provider=provider, model=model.strip(), base_url=base_url.strip(),
                         api_style=api_style, updated_at=now)

    def read_if_current(self, *, user_id: int, provider: str, model: str, matches):
        """Validate the displayed destination before decrypting the same record."""
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT base_url,api_style,updated_at,key_cipher,key_nonce FROM user_provider_keys "
                "WHERE user_id=? AND provider=? AND model=?", (user_id, provider, model),
            ).fetchone()
        if row is None:
            return None, None
        record = KeyRecord(provider=provider, model=model, base_url=row[0], api_style=row[1], updated_at=row[2])
        if not matches(record):
            return None, None
        return record, decrypt_key(row[3], row[4], user_id=user_id, provider=provider, env=self._env)

    def save_if_current(self, *, user_id: int, provider: str, model: str, base_url: str,
                        api_style: str, api_key: str, expected_updated_at: float | None) -> KeyRecord | None:
        """Atomically save only the record whose displayed destination was confirmed."""
        with self._cursor() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute(
                "SELECT updated_at FROM user_provider_keys WHERE user_id=? AND provider=? AND model=?",
                (user_id, provider, model),
            ).fetchone()
            if (current[0] if current else None) != expected_updated_at:
                return None
            return UserKeyStore(conn, env=self._env).upsert(
                user_id=user_id, provider=provider, model=model, base_url=base_url,
                api_style=api_style, api_key=api_key,
            )

    def delete(self, *, user_id: int, provider: str, model: str) -> bool:
        with self._cursor() as conn, conn:
            cur = conn.execute(
                "DELETE FROM user_provider_keys WHERE user_id=? AND provider=? AND model=?",
                (int(user_id), provider, model.strip()),
            )
            changed = cur.rowcount > 0
        return changed

    # ---------------------------- 读 ----------------------------

    def list_for_user(self, user_id: int) -> list[KeyRecord]:
        with self._cursor() as conn:
            rows = conn.execute(
                """SELECT provider, model, base_url, api_style, updated_at
                   FROM user_provider_keys WHERE user_id=? ORDER BY updated_at DESC""",
                (int(user_id),),
            ).fetchall()
        return [
            KeyRecord(
                provider=r["provider"], model=r["model"], base_url=r["base_url"],
                api_style=r["api_style"], updated_at=r["updated_at"],
            )
            for r in rows
        ]

    def get_key(self, *, user_id: int, provider: str, model: str) -> str | None:
        """取明文 key。**仅供装配 driver 时使用**，不得在 API 响应里返回。

        查询条件同时包含 user_id 与 provider，且解密时 AAD 再次校验，
        因此无法跨用户读取。
        """
        with self._cursor() as conn:
            row = conn.execute(
                """SELECT key_cipher, key_nonce FROM user_provider_keys
                   WHERE user_id=? AND provider=? AND model=?""",
                (int(user_id), provider, model.strip()),
            ).fetchone()
        if row is None:
            return None
        return decrypt_key(row["key_cipher"], row["key_nonce"],
                           user_id=user_id, provider=provider, env=self._env)

    def get_override(self, *, user_id: int, provider: str,
                     model: str) -> dict[str, Any] | None:
        """装配 driver 用：返回含明文 key 的配置覆盖；无记录返回 None。"""
        with self._cursor() as conn:
            row = conn.execute(
                """SELECT base_url, model, api_style, key_cipher, key_nonce
                   FROM user_provider_keys WHERE user_id=? AND provider=? AND model=?""",
                (int(user_id), provider, model.strip()),
            ).fetchone()
        if row is None:
            return None
        return {
            "base_url": row["base_url"],
            "model": row["model"],
            "api_style": row["api_style"],
            "api_key": decrypt_key(row["key_cipher"], row["key_nonce"],
                                   user_id=user_id, provider=provider, env=self._env),
        }


def generate_secret_key() -> str:
    """生成一个可写入 .env 的主密钥（base64）。供运维/文档使用。"""
    return base64.b64encode(os.urandom(KEY_BYTES)).decode("ascii")
