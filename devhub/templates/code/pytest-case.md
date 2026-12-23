# 样板：pytest 用例

- 适用：为配置校验、纯函数、API 行为补离线回归用例。
- 来源：`tests/test_config_validation.py`（保护「配置改了但没生效」的静默故障）。
- 落位：测试放 `tests/test_<module>.py`；需要真实索引的用例在签名里加 `index_ready` fixture，缺索引时 skip。

```python
"""{{被测模块}}：{{要保护的故障类型}}。

为什么需要它：{{不写这条用例，回归会以什么方式静默发生}}。
"""
from __future__ import annotations

import pytest

from app.{{module}} import {{symbol}}


def test_{{行为}}_when_{{条件}}(tmp_path):
    # 1) 最小输入：临时文件放 tmp_path，不写真实 data/、logs/
    target = tmp_path / "input.txt"
    target.write_text("...", encoding="utf-8")

    # 2) 执行被测路径
    result = {{symbol}}(target)

    # 3) 断言可观察行为，不断言实现细节
    assert result == {{期望值}}
```

照抄检查：

- [ ] 不出网、不连真实外部服务；需要 HTTP 时 monkeypatch HTTP 层。
- [ ] 不拆 `tests/conftest.py` 的离线开关；不写真实 `data/auth.db` / `logs/traces.jsonl`。
- [ ] 缺索引用 `index_ready` skip，不改成 fail、不偷偷建索引。
- [ ] 异常路径用 `pytest.raises(..., match=...)` 锁定错误类型与关键文案。
