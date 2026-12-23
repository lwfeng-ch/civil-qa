# 代码模板（从存量代码提炼）

> 位置：`devhub/templates/code/`；登记在 `.claude/conventions/dev-profile.md` 的 `代码模板目录`。
> 提炼日期：2026-12-23。来源：`app/api/public.py`、`app/api/configmeta.py`、`web/src/views/NotFound.vue`、`tests/test_config_validation.py`。
> ⛔ 模板是骨架，不是可直接运行的业务代码。落位前先读 `devhub/项目规范.md`（2.2 / 2.3 / 2.5）与 `devhub/流程契约.md`；占位符 `{{...}}` 必须全部替换。

| 文件 | 用途 | 主要来源 |
|---|---|---|
| `fastapi-router.md` | 新增 FastAPI 路由模块 | `app/api/configmeta.py`、`app/api/public.py` |
| `vue-view.md` | 新增 Vue 3 页面 | `web/src/views/NotFound.vue`、`web/src/App.vue`、`web/src/api.js` |
| `pytest-case.md` | 新增离线 pytest 用例 | `tests/test_config_validation.py` |

## 公共约束（照抄时必须保留）

- 接口鉴权：除公开端点外，路由必须挂 `Depends(require_permission(...))`；权限点与 `app/auth/rbac.py::MENU_SPEC` 对齐。
- 依赖方向：`app/api/*` 调 `app/loop/`、`app/retrieval/`、`app/corpus/`；不要反向 import。
- 配置：未知键抛 `ConfigError`；新增键同步改 `app/config.py` 与 `config.yaml` 的校验口径。
- 观测：新出网调用必须走既有收口，确保 `obs_spans` 能记录并按整键脱敏。
- 测试：必须离线（`tests/conftest.py` 已注入 `CIVIL_QA_OFFLINE=1`）；不得写真实 `data/*.db`、`logs/traces.jsonl`。
- 注释写「为什么」（反例、代价、被否方案），不复述代码。
