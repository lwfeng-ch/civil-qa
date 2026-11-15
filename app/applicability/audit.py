"""落盘「待人工核验清单」：只列候选与字面依据，不生成法律结论。

任务明令禁止「未经核验就批量生成法律结论性元数据」。语料里没有适用条件字段，
本模块因此**只做一件事**：把正文里字面出现了行为能力档位词 / 构成要件词的条文
列成清单，交给人工去判「这条到底适用于谁」。

两处刻意的设计：

- 清单里没有 ``required_subjects`` 之类的结论列，只有一个空的「人工核验结论」；
- ``schema.load_annotations`` 只接受 ``verification_status == "verified"`` 且填了
  ``source`` 与 ``verified_by`` 的记录，所以本清单原样回填也**不会**参与判定。
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path

from .conditions import capacity_terms_in, element_terms_in, is_reference_article
from .schema import ANNOTATION_SCHEMA_VERSION

_PREAMBLE = (
    "# 待人工核验清单 · 条文适用条件\n\n"
    "> 本清单**不含**任何法律结论，只列出「条文正文里字面命中了条件词」的候选，\n"
    "> 供人工核验后回填 `verification_status: verified` 的标注记录。\n"
    "> 未核验的记录不会进入判定路径（`app/applicability/schema.py::load_annotations`）。\n\n"
)


def build_checklist(rows: Iterable[Mapping], limit: int = 0) -> list[dict]:
    """从语料行里挑出「正文含条件词」的条文，产出待核验候选。"""
    out: list[dict] = []
    for r in rows:
        text = str(r.get("text") or "")
        terms = list(capacity_terms_in(text)) + list(element_terms_in(text))
        if not terms:
            continue
        out.append(
            {
                "article_id": str(r.get("id") or ""),
                "law_abbr": str(r.get("law_abbr") or ""),
                "article_no": r.get("article_no"),
                "terms": terms,
                "reference_article": is_reference_article(text),
                "verdict": "",
                "verified_by": "",
                "notes": "",
            }
        )
        if limit and len(out) >= limit:
            break
    return out


def render_markdown(rows: list[dict], source: str = "data/index/articles.jsonl") -> str:
    """渲染成 Markdown 表格；空列留白给人工填写。"""
    lines = [
        _PREAMBLE,
        f"- 数据来源：`{source}`\n",
        f"- 标注结构版本：`schema_version={ANNOTATION_SCHEMA_VERSION}`\n",
        f"- 候选条数：**{len(rows)}**（全量候选，未做抽样）\n\n",
        "| # | 条文 id | 字面命中条件 | 指引性条文 | 人工核验结论 | 核验人 | 备注 |\n",
        "|---|---|---|---|---|---|---|\n",
    ]
    for i, r in enumerate(rows, 1):
        terms = "、".join(r.get("terms") or [])
        lines.append(
            f"| {i} | {r.get('article_id', '')} | {terms} | "
            f"{'是' if r.get('reference_article') else '否'} | "
            f"{r.get('verdict', '')} | {r.get('verified_by', '')} | {r.get('notes', '')} |\n"
        )
    lines.append(
        "\n## 回填要求\n\n"
        "1. 只填 **人工核验结论**（直接适用 / 辅助依据 / 可能相关 / 不适用 / 信息不足）；\n"
        "2. 每条必须写清依据（条文原文位置），并签名到 **核验人**；\n"
        "3. 回填后转成 JSONL 标注，`verification_status` 写 `verified`，否则不生效。\n"
    )
    return "".join(lines)


def write_checklist(path: str | Path, rows: list[dict], source: str = "data/index/articles.jsonl") -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(render_markdown(rows, source), encoding="utf-8")
    return p
