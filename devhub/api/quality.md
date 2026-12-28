# 运行质量统计

`GET /api/monitor/quality?hours=24` 需要 `monitor.read`。时间窗为 1–720 小时。观测库不可用时返回 `available=false` 和 `window_hours`。可用时只读统计时间窗内的观测记录。`running` 单列，`total` 为已结束记录数。

## TASK-20261223-03 · 监控口径

| 字段 | 计算 | 使用说明 |
|---|---|---|
| `retry_count` | 已结束记录中 `attempts >= 2` 的记录数 | 一条请求多次交卷只计一次。已记录的交卷次数受补引抵扣和强制作答路径影响，不能据此推算网络重试次数 |
| `retry_rate` | `retry_count / retry_rate_denominator` | 旧版按 `attempts > 0` 计入首次提交，本次修正为再次交卷占比 |
| `retry_rate_denominator` | `total` | 含未交卷的已结束记录 |
| `degrade_rate` | 已降级记录数除以 `degrade_rate_denominator` | 只看 `status=degraded` |
| `degrade_rate_denominator` | 已结束记录扣除没有门控原因的 `error` | 与交卷次数的分母独立 |
| `refusal_rate` | `status.give_up / total` | 展示为放弃作答率，含重试耗尽等原因。法律上的正确拒答需要另行核对 |
| `error_rate` | `status.error / total` | 执行异常比例 |

比率保留四位小数。分母为零时接口保留原数值 `0`，前端按分母显示暂无样本。`retry_count`、`retry_rate_denominator` 和 `degrade_rate_denominator` 为新增字段。旧响应缺少口径证据时不以新标签展示旧比率。

验收入口为 `tests/test_quality_api.py`。离线使用独立的 SQLite 样本，不依赖真实观测库。

## TASK-20261224-03 · 问答交付和监控原因（设计待确认、待实施）

[变更单 B2、C1](../tasks/TASK-20261224-03-问答未答原因与拒答判定/task-info.md) 约定以下可选增量。请求、权限、原状态、限流、配额、重试头、SSE 事件与原计数均保留。

| 既有入口 | 拟增加的响应 |
|---|---|
| `POST /api/chat` 的 `result`、`GET /api/chat/stream` 的 `result.data`，含前置拦截 | `outcome_reason`。`answer` 按最终交付给安全提示和下一步，`citations` 为空时不承诺有下文。已有安全提示优先。无结果的错误仍走原错误路径，未知异常用通用提示，不回显异常正文 |
| `GET /api/chat/session`、`GET /api/monitor/session/{session_id}` | 助手 `messages[].meta.outcome_reason`，旧消息按留存证据安全投影。用户只读本人会话，跨主体仍 404。管理会话沿用原权限，另附 `obs_available`。禁用或链路查询失败仍返回已授权消息、空链路和 `false`，统计不可用。成功空集为 `true`。缺字段时标可用性未记录 |
| `POST /api/ask`、`GET /api/ask/stream` | 结果对象和 SSE `result.data` 附同名原因。单次熔断保留 503、重试头和 SSE `llm_breaker`，不建会话。按 `ServiceDegraded` 类型记 `service_unavailable`。单次根链路 `error` 计一次终态，聊天根错误只标过程，独立兜底计一次终态。禁止从异常文本推断 |
| `GET /api/monitor/traces`、`/api/monitor/trace/{trace_id}`、`/api/monitor/overview` 的 `recent`、上述管理会话的 `traces` | 保留执行 `status`，追加 `outcome_reason` 和可选 `outcome_intermediate`。列表不新增原始检查、元数据或错误正文。沿用 `monitor.read` 和禁用时 503，管理会话按上行规则独立降级 |
| `GET /api/monitor/trace/{trace_id}` 问答详情 | `delivery_confirmed=true` 且非中间链路才返回最终安全交付的 `answer`。替换后只展示实际安全提示。无标记、标记非法、写入失败、未交付或仅过程时服务端置 `answer=""`，前端也须验标记，提示“未记录安全交付正文”。不得从原稿、事件、元数据或异常补正文。保留原终态，原因另列 |
| `GET /api/monitor/quality`、`GET /api/monitor/overview` | 前者顶层、后者 `quality` 内增加 `outcome_counts`（按原因计数）、`outcome_denominator`（本窗口可判读的已结束问答链路数，含原因未知）、`answered_count`（正常交付数）。两端各用原 `hours`、`started_at` 过滤，取 `kind=chat/qa`，排除 `running` 和明确中间链路。按链路 ID 计，`sum(outcome_counts) + answered_count = outcome_denominator`。原 `total/status` 等仍按原全集统计，不从分页或抽样推总数 |

`outcome_reason` 取 `verification_failed`（核验未通过）、`no_evidence`（明确未找到直接依据）、`out_of_scope`（明确范围拦截）、`other_block`（其他明确拦截）、`service_unavailable`（服务中断）、`time_limit`（超时）、`execution_error`（其他已证实执行故障）、`unknown`（未答原因未记录或证据冲突）。正常交付为 `null`。过程、无关链路和旧版可缺字段。原因只取终局证据，具体优先级见 C1。停用、读失败沿用 `quality.available=false`，零分母显示暂无样本，旧响应缺字段显示未记录。

以上设计与[评测设计](eval.md#拒答判定task-20261224-03设计待确认待实施)共用原因码。历史回放不改原记录，管理端保留原始终态。
