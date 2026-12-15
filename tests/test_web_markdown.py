"""前端 Markdown 渲染与安全的守卫。

两个 node 脚本 + 一条 pytest 入口，理由：
- 渲染器是 JS（`web/src/markdown.js`），核心断言只能在 JS 里跑才不含转译层；
- 但「改样式/换渲染器不许退化成字面 `##`」「不许被 XSS 载荷穿透」这两条契约
  必须进**质量门**，否则只靠人手跑一次 node 脚本，等于没有守卫。

设计取舍：
- 缺 node 时 **skip** 而不是 fail —— 环境缺前置 ≠ 契约违规（与 `index_ready` 同惯例）；
- 不联网、不装依赖、不构建 dist，只跑纯函数断言（合计 <1s）。

一条命令跑全部前端守卫：`bash web/tests/regression.sh`
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WEB_TESTS = ROOT / "web" / "tests"
RENDER = WEB_TESTS / "markdown.smoke.mjs"
SECURITY = WEB_TESTS / "security.smoke.mjs"
DISCRIMINATOR = WEB_TESTS / "one_cmd.mjs"


def _node() -> str:
    node = shutil.which("node")
    if not node:
        pytest.skip("未找到 node，跳过前端 Markdown 渲染守卫")
    return node


def _run(script: Path, *args: str) -> str:
    node = _node()
    assert script.exists(), f"缺少前端守卫脚本：{script}"
    proc = subprocess.run(
        [node, str(script), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    assert proc.returncode == 0, f"{script.name} 失败：\n{out}"
    return out


def test_markdown_smoke_passes() -> None:
    """固定样本（traces.jsonl:246 同构）必须渲染出块级标签，且无字面标记。"""
    out = _run(RENDER)
    assert "0 failed" in out, f"渲染回归未全过：\n{out}"


def test_xss_payloads_are_escaped() -> None:
    """14 类载荷必须全部退化为纯文本：无元素注入 / 无事件属性 / 无危险协议。"""
    out = _run(SECURITY)
    assert "全部载荷安全" in out, f"存在未安全处理的载荷：\n{out}"


def test_discriminator_reports_rendered() -> None:
    """区分命令在生产渲染器下必须判「已渲染」，在 --legacy 下必须判「原样透传」。

    这条守的是**判据本身的判别力**：如果两侧都判「已渲染」，说明判据失灵，
    回归基准会变成永远通过的空断言。
    """
    assert "已渲染" in _run(DISCRIMINATOR), "生产渲染器未被判定为已渲染"
    assert "原样透传" in _run(DISCRIMINATOR, "--legacy"), "旧实现未被判定为原样透传"


def test_renderer_has_no_third_party_markdown_dep() -> None:
    """守卫「零依赖」这条决定：出现 marked/markdown-it 说明有人绕开了自研渲染器。"""
    pkg = (ROOT / "web" / "package.json").read_text(encoding="utf-8")
    for banned in ("marked", "markdown-it", "remark", "micromark", "dompurify"):
        assert banned not in pkg.lower(), (
            f"web/package.json 出现 {banned}：本项目要求零运行时依赖的 Markdown 子集渲染器，"
            "见 web/src/markdown.js 顶部注释"
        )
