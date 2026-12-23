# 样板：FastAPI 路由

- 适用：在 `app/api/` 下新增一组接口。
- 来源：`app/api/configmeta.py`（鉴权 + 只读元数据）、`app/api/public.py`（公开端点 + 配置读取）。
- 落位：新文件放 `app/api/<module>.py`，并在 `app/api/server.py` 的 `include_router(...)` 区域注册。

```python
"""{{模块名}}接口（{{业务说明}}）。

权限点：`{{permission.point}}`（公开端点请写明「公开，无权限点」）。
为什么需要它：{{一句话说清存在理由；避免复制已有路由的职责}}。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ..auth.deps import require_permission
from .runtime import cfg as _cfg

# 权限点与菜单同源：前端 meta.perm 必须与 app/auth/rbac.py::MENU_SPEC 逐字一致。
router = APIRouter(
    prefix="/api",
    tags=["{{tag}}"],
    dependencies=[Depends(require_permission("{{permission.point}}"))],
)


@router.get("/{{resource}}")
def get_{{resource}}(limit: int = 20) -> dict:
    """{{返回什么、分页/空结果口径、哪些字段绝不回显}}。"""
    if limit < 1:
        raise HTTPException(422, "limit 必须 >= 1")
    return {"items": [], "total": 0}
```

照抄检查：

- [ ] 路由前缀统一 `/api`；同一路径不要重复注册。
- [ ] 只有真正公开的端点才省略 `require_permission`，并在模块文档里写明原因。
- [ ] 密钥类字段只写不读；响应不出现 `api_key` / `authorization` / `token` / `secret` 明文。
- [ ] 错误沿用 `HTTPException` 或既有统一错误结构，不自造返回格式。
