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
