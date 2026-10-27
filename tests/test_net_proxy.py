"""代理环境变量的容错契约。

背景：`no_proxy` 里带方括号 IPv6（如 `[::1]`）会让 httpx 0.28 在**构造 Client 时**
抛 `InvalidURL: Invalid port: ':1]'`。这个异常发生在建连之前，却表现为
「模型端点调用失败」，2026-10-23 曾因此把本机环境问题误判成 NVIDIA 服务端 500。

因此这里锁三条行为：
1. 畸形条目被摘掉，有效条目（localhost / 内网）必须保留——不能整个清空；
2. 清理是幂等的，重复调用不会重复告警；
3. 修好后 `httpx.Client()` 真能构造出来（不是只改了字符串没解决问题）。
"""
from __future__ import annotations

import os

import pytest

from app.net import proxy_env_problems, sanitize_proxy_env


@pytest.fixture
def proxy_env(monkeypatch):
    """可写的代理环境夹具，并在用例结束后还原，避免污染其它用例。

    注意：Windows 的环境变量名大小写不敏感，`no_proxy` 与 `NO_PROXY` 是**同一个键**。
    因此这里先统一清空（delenv 任一写法即可清掉两者），再只设小写，
    否则「设好小写后再删大写」会把刚设的值一起删掉。
    """

    def _set(no_proxy):
        monkeypatch.delenv("no_proxy", raising=False)
        monkeypatch.delenv("NO_PROXY", raising=False)
        if no_proxy is not None:
            monkeypatch.setenv("no_proxy", no_proxy)

    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    return _set


def test_bracketed_ipv6_is_detected(proxy_env):
    proxy_env("localhost,127.0.0.1,::1,[::1]")
    problems = proxy_env_problems()
    assert any("[::1]" in p for p in problems)


def test_valid_entries_are_kept(proxy_env):
    proxy_env("localhost,127.0.0.1,10.0.0.0/8,[::1]")
    removed = sanitize_proxy_env()
    assert removed.get("no_proxy") == ["[::1]"]
    kept = os.environ["no_proxy"].split(",")
    # 关键断言：有效的内网条目必须还在，否则本机请求会被推上代理
    assert "localhost" in kept
    assert "127.0.0.1" in kept
    assert "10.0.0.0/8" in kept
    assert "[::1]" not in kept


def test_all_invalid_falls_back_to_localhost(proxy_env):
    """全部畸形时不能清空——清空后连 127.0.0.1 都会走代理。"""
    proxy_env("[::1],[2001:db8::1]:8080")
    sanitize_proxy_env()
    assert os.environ["no_proxy"] == "localhost,127.0.0.1"


def test_sanitize_is_idempotent(proxy_env):
    proxy_env("localhost,[::1]")
    sanitize_proxy_env()
    second = sanitize_proxy_env()
    assert second == {}


def test_client_constructs_after_sanitize(proxy_env):
    """端到端：畸形环境下 httpx.Client() 会炸，清理后必须能构造。"""
    httpx = pytest.importorskip("httpx")
    proxy_env("localhost,127.0.0.1,::1,[::1]")

    with pytest.raises(Exception):
        httpx.Client(timeout=1)

    sanitize_proxy_env()
    client = httpx.Client(timeout=1)
    client.close()


def test_new_client_raises_readable_error(proxy_env, monkeypatch):
    """new_client 把环境类失败翻译成可读错误，而不是裸 InvalidURL。"""
    import app.net as net

    proxy_env("localhost")

    def boom(timeout, **kwargs):
        raise ValueError("boom")

    monkeypatch.setattr("httpx.Client", boom)
    with pytest.raises(RuntimeError) as ei:
        net.new_client(1.0)
    assert "本机环境问题" in str(ei.value)
    assert "模型端点故障" in str(ei.value)


def test_no_env_is_noop(proxy_env):
    proxy_env(None)
    assert proxy_env_problems() == []
    assert sanitize_proxy_env() == {}
