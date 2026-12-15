"""统一错误处理：机器可读 code、请求号、未捕获异常不裸奔。

为什么必须保留 `detail` 顶层键
------------------------------
既有 40+ 处前端代码与全部测试都按 `r.json()["detail"]` 取错误文案
（例如 `tests/test_auth_api.py` 断言 `"用户名或密码错误" in r.json()["detail"]`）。
所以本模块**只在 detail 之外追加键**，绝不把 detail 换成嵌套结构。
一旦有人把它改成 `{"error": {"message": ...}}`，前端会集体显示 `undefined`，
而测试会红——但红在断言字符串上，不在契约上，容易被人顺手改测试糊过去。

为什么未捕获异常不回显文本
--------------------------
`str(exc)` 里可能含绝对路径、SQL 片段、甚至上游响应体（可能带 key 的片段）。
本仓库已归档过「异常文本把本机代理问题伪装成远端 500」的案例，因此 500 一律
只回 `服务器内部错误` + `request_id`，细节只进日志与服务端审计。

`request_id` 的用途
------------------
排障时把「用户截图里的那一次请求」与日志/审计里那一行对上。客户端已带合法
`X-Request-ID` 时沿用（便于反向代理串联），否则服务端生成。
"""
from __future__ import annotations

import logging
import re
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

_log = logging.getLogger(__name__)

#: 客户端可沿用的 request id 形态。限长是因为它会进日志与响应头。
_REQ_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

#: 状态码 → 默认错误码。只覆盖「前端需要分支处理」的那些，
#: 其余给 `http.error`：宁可给一个通用码，也不要为每个状态码臆造语义。
_STATUS_CODE = {
    400: "request.invalid",
    401: "auth.required",
    403: "auth.forbidden",
    404: "not_found",
    405: "method.not_allowed",
    409: "conflict",
    422: "request.invalid",
    429: "rate_limited",
    500: "internal.error",
    503: "service_unavailable",
}

REQUEST_ID_HEADER = "X-Request-ID"
ERROR_CODE_HEADER = "X-Error-Code"


def request_id_of(request: Request) -> str:
    return str(getattr(request.state, "request_id", "") or "")


def error_code_of(status: int, exc: HTTPException | None = None) -> str:
    """错误码解析顺序：显式头 → 状态码映射 → 通用码。

    显式头优先，是为了让个别端点（如注册重名 409）能给出比 409→conflict
    更具体的 `auth.username.taken`，而不必为它改全局映射表。
    """
    if exc is not None:
        headers = getattr(exc, "headers", None) or {}
        explicit = headers.get(ERROR_CODE_HEADER)
        if explicit:
            return str(explicit)
    return _STATUS_CODE.get(status, "http.error")


def _body(detail: object, code: str, request: Request) -> dict:
    return {"detail": detail, "code": code, "request_id": request_id_of(request)}


def install(app: FastAPI) -> None:
    """挂上全部异常处理器。由 server.py 在 include_router 之前调用。

    为什么必须注册**三个**处理器而不是一个
    ------------------------------------
    1. `fastapi.HTTPException` —— 我们自己 `raise HTTPException(401, "...")` 抛的。
    2. `starlette.exceptions.HTTPException` —— **框架层**抛的：路由不存在（404）、
       方法不允许（405）、静态文件错误等。实测 `starlette.HTTPException.__mro__`
       不含 fastapi 版，所以只注册 fastapi 版时，405 的响应体里**没有 code 与
       request_id** —— 前端无法按 code 分支，排障也拿不到请求号。
    3. `RequestValidationError` —— FastAPI 的 422，它**不继承** HTTPException
       （它是 `ValidationException` 子类），走的是框架默认处理器，同样缺 code/request_id。

    三者的响应体保持同构：`{"detail": ..., "code": ..., "request_id": ...}`。
    """
    from starlette.exceptions import HTTPException as StarletteHTTPException

    @app.exception_handler(StarletteHTTPException)
    async def _http_exc(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        status = int(getattr(exc, "status_code", 500))
        # detail 原样透传：它可能是字符串，也可能是 FastAPI 结构化列表（422 场景）。
        body = _body(exc.detail, _code_of(status, exc), request)
        headers = dict(getattr(exc, "headers", None) or {})
        rid = request_id_of(request)
        if rid:
            headers[REQUEST_ID_HEADER] = rid
        # X-Error-Code 是内部约定，不往外发：对外只留 code 字段，避免响应头与响应体
        # 两处事实源不一致（头在代理重写时会丢，体不会）。
        headers.pop(ERROR_CODE_HEADER, None)
        return JSONResponse(status_code=status, content=body, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def _validation_exc(request: Request, exc: RequestValidationError) -> JSONResponse:
        # errors() 里可能含不可 JSON 序列化的对象（如 ValueError 实例），
        # 用 jsonable_encoder 收敛，否则 422 会变成 500。
        from fastapi.encoders import jsonable_encoder

        detail = jsonable_encoder(exc.errors())
        headers = {}
        rid = request_id_of(request)
        if rid:
            headers[REQUEST_ID_HEADER] = rid
        return JSONResponse(
            status_code=422,
            content=_body(detail, "request.invalid", request),
            headers=headers,
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        rid = request_id_of(request)
        path = request.url.path
        _log.exception("未捕获异常 path=%s request_id=%s", path, rid)
        # best-effort 审计：审计失败不得把 500 变成第二个异常（那样用户看到的是栈）
        try:
            from ..auth.deps import auth_store

            user = getattr(request.state, "user", None)
            auth_store().audit(
                "system.error",
                actor=f"u:{user['id']}" if user else getattr(request.state, "owner_id", "anon"),
                role=(user or {}).get("role", "anon"),
                target=path,
                # 只记异常类型名，不记 str(exc)：后者可能带路径、SQL 或上游响应片段
                after=type(exc).__name__,
                ip=request.client.host if request.client else "",
                result="error",
            )
        except Exception:  # noqa: BLE001 审计是旁路
            _log.debug("system.error 审计写入失败", exc_info=True)
        headers = {REQUEST_ID_HEADER: rid} if rid else None
        return JSONResponse(
            status_code=500,
            content=_body("服务器内部错误", "internal.error", request),
            headers=headers,
        )


def _code_of(status: int, exc: object) -> str:
    """与 `error_code_of` 同逻辑，但接受 starlette 异常对象（鸭子类型取 headers）。"""
    headers = getattr(exc, "headers", None) or {}
    explicit = headers.get(ERROR_CODE_HEADER)
    if explicit:
        return str(explicit)
    return _STATUS_CODE.get(status, "http.error")


def new_request_id(incoming: str | None = None) -> str:
    if incoming and _REQ_ID_RE.match(incoming):
        return incoming
    return uuid.uuid4().hex
