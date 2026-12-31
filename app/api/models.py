"""模型与密钥管理接口（P1：生成模型可切换，多用户隔离）。

为什么单独一个模块而不是塞进 admin.py
------------------------------------
`admin.py` 已经 400+ 行且职责是「语料/检索/评测/轨迹」。模型配置是**新的关注点**，
且涉及密钥安全，独立成文件更容易 Review 与测试。路由仍挂在 `/api` 下、同样要求管理员。

安全红线（本模块的全部意义）
--------------------------
1. **永不回显密钥**：`GET` 只返回 `key_set: bool`，不返回明文、密文、甚至末位提示。
2. **永不落 config.yaml**：用户密钥只进 `user_provider_keys`（AES-GCM 加密）。
3. **永不跨用户**：所有查询强制带当前会话的 `user_id`；解密 AAD 再校验一次。
4. **主密钥缺失时整体关闭**：`available()` 为 False 时这些端点返回明确错误，
   **绝不降级为明文存储**。
"""
from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ..auth import keystore as K
from ..auth.deps import auth_store, require_admin, require_permission
from ..loop import providers as P
from .runtime import cfg as _cfg

router = APIRouter(
    prefix="/api", tags=["models"], dependencies=[Depends(require_permission("admin.models"))]
)


# ---------------------------------------------------------------- 依赖装配


def _key_store() -> K.UserKeyStore:
    """当前请求的密钥存储。主密钥缺失时抛 503 并说明原因。

    注意连接生命周期：`AuthStore._conn()` 每次返回**新连接**（WAL + busy_timeout），
    本模块的调用点都是「一次请求内完成一次读写」，所以用 `closing` 包住即可，
    不做跨请求连接复用——复用会引入线程安全问题，收益也不值得。
    """
    if not K.available():
        raise HTTPException(
            503,
            "密钥存储未启用：未配置 CIVIL_QA_SECRET_KEY（32 字节 base64）。"
            "该功能不会降级为明文存储。",
        )
    store = auth_store()
    # 传**工厂**而不是连接对象：FastAPI 把同步端点丢线程池，而 sqlite3 连接有线程
    # 亲和性，复用同一连接会抛 ProgrammingError。工厂路径每次现开现关，天然安全。
    return K.UserKeyStore(store._conn, env=None)  # noqa: SLF001 - 同包内复用连接工厂


def _user_id(request: Request) -> int:
    user = require_admin(request)
    uid = user.get("id")
    if not isinstance(uid, int):
        raise HTTPException(401, "无法确定当前用户")
    return uid


# ---------------------------------------------------------------- 模型目录


@router.get("/models")
def list_models() -> dict[str, Any]:
    """可选的模型目录 + 上下文上限。前端据此渲染下拉框与上限校验。"""
    cfg = _cfg()
    cur = cfg.llm
    return {
        "presets": [dict(p.to_public(), base_url=p.base_url) for p in P.chat_presets()],
        "server_key_base_url": cur.base_url.rstrip("/") if cur.api_key else "",
        # embedding 模型单列：换它会要求重建索引，不能与对话模型混在下拉里
        "embedding_presets": [p.to_public() for p in P.PRESETS if "embedding" in p.tags],
        "current": {
            "provider": cur.provider,
            "api_style": getattr(cur, "api_style", "openai"),
            "model": cur.model,
            "base_url": cur.base_url,
            "context_window": cur.context_window,
            "max_tokens": cur.max_tokens,
            # 只告诉前端「服务级是否配了 key」，绝不给出 key 本身
            "server_key_set": bool(cur.api_key),
        },
        "custom_context_cap": P.CUSTOM_CONTEXT_CAP,
        "secret_store_available": K.available(),
    }


# ---------------------------------------------------------------- 连通性测试


class TestRequest(BaseModel):
    provider: str = ""
    model: str
    api_style: str = "openai"
    base_url: str = ""
    api_key: str = ""
    #: 不给 key 时用服务级 key（测试「已配置好的 NVIDIA/Google 是否可用」）
    use_server_key: bool = False


@router.post("/models/test")
def test_model(body: TestRequest, request: Request) -> dict[str, Any]:
    """用给定（或服务级）凭据发一次**最小**请求，验证连通性。

    只发 1 个极短 prompt、限制输出 token，成本可忽略。
    返回**不含任何凭据**：只给 ok/延迟/模型回复片段。
    """
    cfg = _cfg()
    provider = (body.provider or "").strip().lower()
    style = (body.api_style or "openai").strip().lower()
    preset = P.by_model(body.model)

    base_url = (body.base_url or "").strip()
    api_key = (body.api_key or "").strip()
    if preset is not None:
        if base_url and base_url.rstrip("/") != preset.base_url.rstrip("/"):
            raise HTTPException(400, "预设服务地址不一致，请刷新模型目录。")
        base_url = preset.base_url
        style = preset.api_style
    if body.use_server_key:
        if (not base_url or base_url.rstrip("/") != cfg.llm.base_url.rstrip("/")
                or style != cfg.llm.api_style):
            raise HTTPException(403, "服务密钥仅限当前配置的地址与接口类型。")
        api_key = cfg.llm.api_key or ""
    if not base_url:
        raise HTTPException(400, "缺少 base_url（自定义模型必须提供）")
    if not base_url.startswith("https://"):
        # 明文 http 会把 key 暴露在网络上
        raise HTTPException(400, "base_url 必须是 https://，否则 API Key 会明文传输")
    if not api_key:
        raise HTTPException(400, "缺少 api_key（或选择使用服务级密钥）")

    prompt = "只回答两个字：可用"
    t0 = time.time()
    try:
        if style == "gemini":
            text = _probe_gemini(base_url, body.model, api_key, prompt)
        else:
            text = _probe_openai(base_url, body.model, api_key, prompt)
        if not isinstance(text, str) or not text.strip():
            raise HTTPException(400, "服务未返回有效文本，请检查该模型的响应格式。")
    except HTTPException:
        raise
    except Exception as e:  # 上游响应和异常文本可能回显请求数据。
        raise HTTPException(400, f"连接失败，请核对端点和凭据（{type(e).__name__}）。") from None
    return {
        "ok": True,
        "provider": provider or (preset.provider if preset else "custom"),
        "api_style": style,
        "model": body.model,
        "latency_ms": int((time.time() - t0) * 1000),
        "reply_preview": text.replace(api_key, "[已隐去]")[:60],
    }


def _probe_openai(base_url: str, model: str, api_key: str, prompt: str) -> str:
    from ..net import new_client

    url = f"{base_url.rstrip('/')}/chat/completions"
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 32,
        "temperature": 0.0,
    }
    with new_client(30.0) as client:
        r = client.post(url, headers={"Authorization": f"Bearer {api_key}",
                                      "Content-Type": "application/json"}, json=payload)
    if r.status_code >= 400:
        raise RuntimeError(f"HTTP {r.status_code}: {(r.text or '')[:200]}")
    d = r.json()
    return ((d.get("choices") or [{}])[0].get("message") or {}).get("content") or ""


def _probe_gemini(base_url: str, model: str, api_key: str, prompt: str) -> str:
    from ..loop import gemini as G
    from ..net import new_client

    url = f"{base_url.rstrip('/')}/interactions"
    # 输出预算不能太小：Gemini 4 会先产生 thought token（实测 one-shot 就吃掉 29 个），
    # `max_output_tokens=32` 会被思考吃掉预算、返回 `status=incomplete` 且 `steps=[]`，
    # 看起来像「连接成功但空回复」——那是误报。给 512 留足余量。
    payload = {
        "model": model,
        "input": prompt,
        "generation_config": {"temperature": 0.0, "max_output_tokens": 512},
    }
    with new_client(30.0) as client:
        r = client.post(url, headers={"x-goog-api-key": api_key,
                                      "Content-Type": "application/json",
                                      "Api-Revision": G.API_REVISION}, json=payload)
    if r.status_code >= 400:
        raise RuntimeError(f"HTTP {r.status_code}: {(r.text or '')[:200]}")
    data = r.json()
    text = G.extract_output_text(data)
    if not text.strip():
        # 空正文必须区分「模型没输出」与「被预算/安全策略截断」，
        # 否则页面会把一次失败显示成「连接成功」。
        raise RuntimeError(G.describe_empty(data))
    return text


# ---------------------------------------------------------------- per-user 密钥


class KeyUpsert(BaseModel):
    provider: str = Field(min_length=1, max_length=40)
    model: str = Field(min_length=1, max_length=120)
    api_key: str = Field(min_length=1, max_length=512)
    base_url: str = ""
    api_style: str = "openai"


@router.get("/my-keys")
def list_my_keys(request: Request) -> dict[str, Any]:
    """当前用户已配置的密钥**元信息**。永不返回明文或密文。"""
    uid = _user_id(request)
    store = _key_store()
    records = [r.to_public() for r in store.list_for_user(uid)]
    return {"user_id": uid, "keys": records, "count": len(records)}


@router.put("/my-keys")
def upsert_my_key(body: KeyUpsert, request: Request) -> dict[str, Any]:
    """新增/覆盖当前用户的一条密钥（同 provider+model 覆盖）。"""
    uid = _user_id(request)
    store = _key_store()
    preset = P.by_model(body.model)
    base_url = body.base_url.strip()
    style = body.api_style
    if preset is not None:
        style = preset.api_style
        base_url = base_url or preset.base_url
    if style == "openai" and not base_url:
        raise HTTPException(400, "自定义 OpenAI 兼容模型必须提供 base_url")
    if base_url and not base_url.startswith("https://"):
        raise HTTPException(400, "base_url 必须是 https://，否则 API Key 会明文传输")
    try:
        rec = store.upsert(user_id=uid, provider=body.provider, model=body.model,
                           api_key=body.api_key, base_url=base_url, api_style=style)
    except K.KeyStoreError as e:
        raise HTTPException(400, str(e)) from e
    # 审计：只记「谁在何时为哪个 provider 配了 key」，绝不记 key 内容
    auth_store().audit(
        "config.user_key.upsert",
        actor=f"u:{uid}",
        role=(require_admin(request).get("role") or "admin"),
        target=f"{rec.provider}/{rec.model}",
        after="key_set=true",
        ip=request.client.host if request.client else "",
        result="ok",
    )
    return {"ok": True, "key": rec.to_public()}


@router.delete("/my-keys")
def delete_my_key(request: Request, provider: str, model: str) -> dict[str, Any]:
    """删除当前用户的一条密钥。"""
    uid = _user_id(request)
    store = _key_store()
    removed = store.delete(user_id=uid, provider=provider, model=model)
    auth_store().audit(
        "config.user_key.delete",
        actor=f"u:{uid}",
        role=(require_admin(request).get("role") or "admin"),
        target=f"{provider}/{model}",
        after=f"removed={removed}",
        ip=request.client.host if request.client else "",
        result="ok",
    )
    return {"ok": True, "removed": removed}
