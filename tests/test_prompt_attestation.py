# -*- coding: utf-8 -*-
"""`print_prompt_version` 的自证必须反映**实际生效**的提示词版本。

背景（2026-11-15 实测踩到）
---------------------------
`scripts/run_eval.py` 里自证打印原本在 `run_eval()` 之前执行，而 FC 的
`activate_prompt()`（把 `CIVIL_QA_PROMPT` 置为 `FC_PROMPT_VERSION`=v9）要到
`run_eval()` 内部 `build_driver()` 时才触发。于是日志首行打印
「prompt 版本：v4（来源：默认值）」，而最终落盘的 summary 三件套是 v9 ——
**同一份报告里两个版本号矛盾**。

这类「跑的是不是我以为的那份代码」的失效，判据只能是自证三件套本身；
自证自己打印错了，就等于判据失效。修法是在打印前先触发一次 `activate_prompt()`
（幂等、且不覆盖显式设置）。
"""
from __future__ import annotations

import os

from app.loop import protocol as P
from app.loop.fc import FC_PROMPT_VERSION, activate_prompt, fc_enabled


def test_fc_activation_makes_prompt_version_visible(monkeypatch) -> None:
    """FC 开启时，activate_prompt 之后 PROMPT_VERSION 必须已是 FC 的版本。"""
    monkeypatch.setenv("CIVIL_QA_FC", "1")
    monkeypatch.delenv("CIVIL_QA_PROMPT", raising=False)
    assert fc_enabled() is True

    activate_prompt()  # 自证打印前必须发生的这一步

    assert os.environ["CIVIL_QA_PROMPT"] == FC_PROMPT_VERSION
    # 渲染出来的确实是 FC 版本，而不是默认的 v4
    assert P.build_system_prompt() == P.PROMPTS[FC_PROMPT_VERSION].replace(
        "{{TOOLS}}", P.tools_block()
    )


def test_explicit_prompt_version_wins(monkeypatch) -> None:
    """显式指定不能被 activate_prompt 覆盖（诊断复现要能钉住 v5/v6）。"""
    monkeypatch.setenv("CIVIL_QA_FC", "1")
    monkeypatch.setenv("CIVIL_QA_PROMPT", "v5")
    activate_prompt()
    assert os.getenv("CIVIL_QA_PROMPT") == "v5"
    assert P.build_system_prompt() == P.PROMPTS["v5"].replace("{{TOOLS}}", P.tools_block())


def test_fc_off_keeps_default_v4(monkeypatch) -> None:
    """FC 关闭时不得改动默认版本：PROMPT_VERSION 必须仍是 v4。"""
    monkeypatch.delenv("CIVIL_QA_FC", raising=False)
    monkeypatch.delenv("CIVIL_QA_PROMPT", raising=False)
    assert fc_enabled() is False
    assert P.current_version() == "v4"
