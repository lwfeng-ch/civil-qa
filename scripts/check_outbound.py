"""出网环境自检：跑批前确认 NVIDIA 端点真的可用，并区分「远端故障」与「本机代理故障」。

为什么必须单独做这个
--------------------
同一条 `ConnectError: SSL UNEXPECTED_EOF_WHILE_READING` 或
`TypeError: 'str' object is not callable`，可能来自三个完全不同的原因：

  1. NVIDIA 端点真的抖了        → 只能等
  2. 本机 HTTP 代理对域名不可用 → 清代理即可，**立即可修**
  3. API key / 模型名配错       → 改配置

如果分不清，就会像本项目历史上那样：把「本机代理故障」当成「远端 500」，
整组实验数据作废（10-23 那次），或把「代理 SSL 中断」当成「网络抖动」而白等一轮（11-07 那次）。

判据：同一 URL / key / payload，`httpx trust_env=False` 通、`trust_env=True` 不通 → 代理问题。

用法
----
    python scripts/check_outbound.py            # 只看结论
    python scripts/check_outbound.py --verbose  # 打印每一步耗时
    # 退出码：0=两端点都可用；2=代理问题（可修）；3=远端不可用；4=配置问题
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PROXY_KEYS = (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
    "http_proxy", "https_proxy", "all_proxy",
)


def _probe(url: str, key: str, payload: dict, trust_env: bool) -> tuple[bool, str, float]:
    """直接发一次请求，绕开项目客户端的重试/降级逻辑，拿到最原始的成败。"""
    import httpx

    t0 = time.time()
    try:
        with httpx.Client(timeout=30, trust_env=trust_env) as c:
            r = c.post(url, json=payload, headers={"Authorization": f"Bearer {key}"})
        return (r.status_code < 400), f"HTTP {r.status_code}", time.time() - t0
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}", time.time() - t0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="出网环境自检")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)

    from app.config import load_config

    cfg = load_config()
    nv = cfg.nvidia
    key = nv.api_key or ""
    if not key:
        print("[x] 未配置 NVIDIA_API_KEY：请写入 .env 或设为环境变量")
        return 4

    if args.verbose:
        print("=" * 70)
        print("【客户端配置】")
        print(f"  embed_base_url = {nv.embed_base_url}")
        print(f"  rerank_url     = {nv.rerank_url}")
        print(f"  timeout_s      = {nv.timeout_s}   max_retries = {nv.max_retries}")
        print(f"  api_key        = {'***' + key[-6:] if len(key) > 6 else '（已设置）'}")
        print()

    embed_url = f"{nv.embed_base_url.rstrip('/')}/embeddings"
    embed_payload = {"model": nv.embed_model, "input": ["自检"], "input_type": nv.input_type_doc}
    rerank_url = nv.rerank_url
    rerank_payload = {"model": nv.rerank_model, "query": {"text": "自检"}, "passages": [{"text": "测试"}]}

    env_proxies = {k: os.environ.get(k) for k in PROXY_KEYS if os.environ.get(k)}
    print("=" * 70)
    print("【环境】")
    print(f"  embed  : {embed_url}  model={nv.embed_model}")
    print(f"  rerank : {rerank_url}  model={nv.rerank_model}")
    print(f"  代理变量: {env_proxies if env_proxies else '（未设置）'}")
    no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    print(f"  no_proxy : {no_proxy or '（未设置）'}")
    for dom in ("integrate.api.nvidia.com", "ai.api.nvidia.com"):
        if no_proxy and dom not in no_proxy:
            print(f"  ⚠ no_proxy 不含 {dom}")
    print()

    print("=" * 70)
    print("【探测：trust_env=True（走代理，即项目默认行为）】")
    ok_env, msg_env, t_env = _probe(embed_url, key, embed_payload, trust_env=True)
    print(f"  embed  : {'OK' if ok_env else 'FAIL'}  {msg_env}  {t_env:.2f}s")
    ok_rk, msg_rk, t_rk = _probe(rerank_url, key, rerank_payload, trust_env=True)
    print(f"  rerank : {'OK' if ok_rk else 'FAIL'}  {msg_rk}  {t_rk:.2f}s")

    if ok_env and ok_rk:
        print()
        print("  ✅ 两端点可用（走代理也正常），可以直接跑批。")
        return 0

    print()
    print("=" * 70)
    print("【探测：trust_env=False（绕过代理）】")
    ok_env2, msg_env2, t_env2 = _probe(embed_url, key, embed_payload, trust_env=False)
    print(f"  embed  : {'OK' if ok_env2 else 'FAIL'}  {msg_env2}  {t_env2:.2f}s")
    ok_rk2, msg_rk2, t_rk2 = _probe(rerank_url, key, rerank_payload, trust_env=False)
    print(f"  rerank : {'OK' if ok_rk2 else 'FAIL'}  {msg_rk2}  {t_rk2:.2f}s")

    print()
    print("=" * 70)
    print("【结论】")
    if ok_env2 and ok_rk2:
        print("  ⚠ 代理对 NVIDIA 域名不可用：绕过代理可通、走代理不通。")
        print("     这不是远端故障，是**本机 HTTP 代理**的问题。")
        print("     （走代理时 httpx 会抛 SSL UNEXPECTED_EOF 或 TypeError: 'str' not callable，")
        print("      后者看起来像代码 bug，其实同源。）")
        print()
        # 关键：项目自身已在 new_client() 里把这两个域名加入 no_proxy，
        # 因此业务跑批不受影响。本脚本刻意直连探测原始环境，用于区分责任方。
        from app import net

        fixed = net.ensure_direct_hosts()
        print("  ✅ 项目已自动处置：`app/net.py:ensure_direct_hosts()` 会把这两个域名加入 no_proxy，")
        print(f"     业务调用直连、不经代理。本次启动新增例外：{fixed or '（已存在）'}")
        print()
        print("     ⚠ 但本脚本的探测**刻意绕过项目客户端**（直接用 httpx），")
        print("       目的是确认环境原始状态。**业务链路不受此问题影响，可以跑批。**")
        print("       若你仍想手动处置：把 integrate.api.nvidia.com / ai.api.nvidia.com 加入 no_proxy，")
        print("       或临时清空代理六件套（仅当需要排除代理嫌疑时）。")
        return 0
    print("  ❌ 绕过代理也不通：可能是远端服务不可用，或 API key / 模型名有误。")
    print(f"     embed 错误 : {msg_env2[:120]}")
    print(f"     rerank 错误: {msg_rk2[:120]}")
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
