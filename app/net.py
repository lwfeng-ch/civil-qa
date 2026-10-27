"""HTTP 客户端工厂：把「代理环境变量畸形」这一环境缺陷挡在业务层之外。

为什么需要这个模块
------------------
`httpx.Client()` 在构造阶段就会解析 `no_proxy` / `NO_PROXY`，逐个条目当 URL 处理。
其中形如 `[::1]` 的 IPv6 字面量会被 httpx 0.28 解析成「主机空、端口 `:1]`」，
直接抛 `InvalidURL: Invalid port: ':1]'`——**异常发生在建连之前，跟网络、密钥、
服务端全都无关**，但表现却是「模型端点调用失败」。

实测（httpx 0.28.1）：

    no_proxy=localhost,127.0.0.1,::1,[::1]  -> InvalidURL: Invalid port: ':1]'
    no_proxy=localhost,127.0.0.1,::1        -> OK

这个坑的真实代价：2026-10-23 的一次检索消融把向量层「静默失效」判定为
NVIDIA 服务端 500，并据此得出「向量召回不可用」的结论。实际根因是本机代理变量里的
`[::1]`，服务端始终正常。**误判的代价是整组实验数据作废**，所以这里不只做兜底，
还要把「代理变量不可用」显式报出来，而不是让它伪装成远端故障。

设计取舍
--------
1. 只清理**畸形条目**，不清空整个 `no_proxy`：用户配的 `localhost,127.0.0.1` 是有效的，
   抹掉反而让内网请求走上代理。
2. 在 `os.environ` 上原地修正而非只在传参时处理：httpx 还会读 `trust_env`，
   `requests` / `pip` 等其它库同样会踩，修一次比每处各修一遍可靠。
3. 修正动作打印一次警告并在 `proxy_env_problems()` 里留痕，启动自检与 readiness 可复用。
"""
from __future__ import annotations

import os
import re
import threading

# 形如 [::1]、[::1]:8080、[2001:db8::1] 的方括号 IPv6 字面量。
# httpx 的 no_proxy 解析器只接受「主机」或「主机:端口」，带方括号会把它当端口解析。
_BRACKETED_V6 = re.compile(r"^\[[0-9A-Fa-f:.]+\](?::\d+)?$")

_ENV_KEYS = ("no_proxy", "NO_PROXY")
_warned: set[str] = set()
_lock = threading.Lock()


def _is_valid_entry(entry: str) -> bool:
    """判断单个 no_proxy 条目能否被 httpx 正常解析。

    规则来自 httpx._utils.URLPattern：条目会被当作 URL 解析，
    所以「空主机 + 非法端口」是唯一的失败形态，也就是方括号 IPv6。
    """
    e = entry.strip()
    if not e:
        return False
    if _BRACKETED_V6.match(e):
        return False
    # 裸冒号且不止一个（IPv6 无方括号写法）同样会让 httpx 误判端口
    if e.count(":") > 1 and not e.startswith("["):
        return False
    return True


def sanitize_proxy_env() -> dict[str, list[str]]:
    """就地清理 `no_proxy` / `NO_PROXY` 中的畸形条目。

    返回 `{变量名: [被移除的条目]}`，空 dict 表示环境没问题。
    幂等：重复调用不会重复告警。
    """
    removed: dict[str, list[str]] = {}
    for key in _ENV_KEYS:
        raw = os.environ.get(key)
        if not raw:
            continue
        parts = [p for p in raw.split(",")]
        good = [p for p in parts if _is_valid_entry(p)]
        bad = [p.strip() for p in parts if p.strip() and not _is_valid_entry(p)]
        if not bad:
            continue
        # 全是畸形条目时留一个 localhost，避免清空后连本机都走代理
        os.environ[key] = ",".join(good) if good else "localhost,127.0.0.1"
        removed[key] = bad

    for key, bad in removed.items():
        with _lock:
            marker = f"{key}:{','.join(bad)}"
            if marker in _warned:
                continue
            _warned.add(marker)
        print(
            f"[http] 已从 {key} 移除无法解析的代理例外条目 {bad}。"
            f"httpx 会把方括号 IPv6 当成端口（InvalidURL: ':1]'），"
            f"导致所有出网调用在建连前就失败，看起来像远端故障。",
            flush=True,
        )
    return removed


def proxy_env_problems() -> list[str]:
    """只读检查：返回仍然畸形的条目描述，供启动自检与 readiness 使用。"""
    problems: list[str] = []
    for key in _ENV_KEYS:
        raw = os.environ.get(key)
        if not raw:
            continue
        for p in raw.split(","):
            if p.strip() and not _is_valid_entry(p):
                problems.append(f"{key}={p.strip()}")
    return problems


def new_client(timeout: float, **kwargs):
    """构造 httpx.Client，先修环境再建连。

    唯一目的：把「环境问题」与「远端问题」区分开。
    建 Client 失败时抛出带明确指向的 RuntimeError，而不是让
    `TypeError: 'str' object is not callable` 这类伪装过的错误流到上层。
    """
    import httpx

    sanitize_proxy_env()
    try:
        return httpx.Client(timeout=timeout, **kwargs)
    except Exception as e:  # noqa: BLE001 环境类失败要翻译成人能看懂的话
        hint = ""
        probs = proxy_env_problems()
        if probs:
            hint = f"（no_proxy 仍含无法解析的条目：{probs}）"
        raise RuntimeError(
            f"HTTP 客户端构造失败：{type(e).__name__}: {e}{hint}。"
            f"这是本机环境问题，不是模型端点故障——请检查 http_proxy / no_proxy 等代理变量。"
        ) from e
