# 运行中法条覆盖 · 接口契约

[TASK-20261224-05](../tasks/TASK-20261224-05-语料完整性与发布检查/task-info.md) 本地实现，见 [共享核对](../../app/api/runtime.py)、[公开探针](../../app/api/public.py) 和 [管理统计](../../app/api/admin.py)。两处 GET 均无新增入参，旧响应可缺少整个 `corpus_coverage` 对象。

## 共用摘要

`GET /api/ready` 和 `GET /api/stats` 在顶层增 `corpus_coverage`。同一份登记和已加载条文产生相同摘要。仅表示当前进程的登记法源和条号覆盖，不涉及文本版本、法律效力、模型或检索层可用性。

| 字段 | 类型 | 含义 |
|---|---|---|
| `status` | string | `complete` 全部登记法源的预期条号均已覆盖，`incomplete` 有缺口，`unknown` 未能核实 |
| `expected_laws` | integer | 登记法源数，包含配置主法 |
| `complete_laws` | integer | 预期条号全部覆盖的法源数 |
| `expected_articles` | integer | 各法登记的预期条数之和 |
| `covered_articles` | integer | 按法源和有效条号去重后的覆盖数。跨法同号分开计，重复、未登记或越界的条目不能补缺 |

`complete` 与 `incomplete` 均给出四个计数。主法取运行配置 `corpus`，其余法源取 `parser.STATUTE_SOURCES`。登记简称去除首尾空白和书名号后须非空且唯一，每部 `expected_total` 须为正整数。缺索引、无已加载条文、登记无效或核对异常时只给 `status=unknown`。消费方遇旧响应、未知状态或缺少必要字段，显示“未核实”。

逐行按规范化后的 `statute` 匹配登记，旧记录缺失或为空时用 `law_abbr`。两者非空且冲突的行不计。仅统计所属法源 `1..expected_total` 内的整数条号，排除布尔值。额外行不会增加有效覆盖数。

## GET /api/ready

公开摘要不含逐法明细。`checks` 仍恰含 `index_exists`、`articles_loaded`、`articles_complete`、`corpus_db`。顶层 `articles` 保留原始加载行数，`expected_total` 保留主法配置，`checks.articles_complete` 仍比较 `articles >= expected_total`，独立于全库覆盖。

- 索引不存在、条文未加载或语料库路径不存在，任一成立即 HTTP 503、`ok=false`、`degraded=false`。
- 基础条件成立时 HTTP 200、`ok=true`。原阈值未满足或 `corpus_coverage.status` 非 `complete` 时 `degraded=true`，否则为 `false`。
- `retrieval`、`retrieval_degraded`、`retrieval_reasons` 和 `network` 保持独立。无法取得检索快照时，前三项分别回退为 `{}`、`false` 和 `{}`。主法阈值缺失或类型无效时 `checks.articles_complete=false`，覆盖未核实。
- `GET /api/health` 仍只表示存活，HTTP 200、`ok=true`，无新增覆盖字段。索引不存在时两个探针均跳过加载。无法读取条文时 `articles=0`，无法取得检索快照时 `vector_active=null`。

按当前登记，仅加载完整民法典时 `articles=1260`、`expected_total=1260`、`checks.articles_complete=true`。若其余基础条件成立，仍返回 200 和 `degraded=true`，摘要为 `incomplete`、完整 1/24 部、覆盖 1260/3154 条。

## GET /api/stats

保持 `admin.dashboard` 权限和缺库 404。既有 `total` 是数据库收录数，`index.vector_enabled` 和 `index.rerank_enabled` 是配置值。仅观察已加载实例，冷启动或重置后尚无实例时返回 `unknown` 并保留其他统计。

仅在管理端的 `corpus_coverage` 内增加 `gaps` 数组，按登记顺序列出有缺口的法源。完整时为空数组，未核实时省略。每项含 `law_abbr`（登记简称）、`expected`（应有条数）、`covered`（已覆盖条号数）、`missing`（`expected - covered`）。整部缺失时 `covered=0`。不返回原文、源文件路径或内部异常信息。
