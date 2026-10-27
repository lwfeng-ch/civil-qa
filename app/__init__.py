"""民法典智能问答系统。

导入本包时做一件环境层面的清理：把 `no_proxy` 里 httpx 无法解析的条目摘掉。

为什么放在包入口而不是各调用点
------------------------------
`no_proxy` 形如 `...,[::1]` 时，`httpx.Client()` 会在**构造阶段**抛
`InvalidURL: Invalid port: ':1]'`——异常发生在建连之前，跟网络、密钥、服务端都无关，
但表现却是「模型端点调用失败」。2026-10-23 的一次检索消融据此把向量层判成
NVIDIA 服务端 500，整组实验数据作废。

httpx 只会在 `trust_env=True`（默认）时读这些变量，而本项目所有出网调用都走默认行为；
pytest、CLI、uvicorn 三个入口都会经过 `import app`，因此这是唯一能一次覆盖全部分支的位置。
清理只摘畸形条目、保留有效条目，详见 `app/net.py`。
"""
from __future__ import annotations

from .net import sanitize_proxy_env

sanitize_proxy_env()
