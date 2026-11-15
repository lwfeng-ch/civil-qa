"""适用性结果与人工标注的**兼容结构**（语料目前没有这些字段）。

`data/index/articles.jsonl` 每条只有 law / law_abbr / article_no /
article_no_cn / text / part / subpart / chapter / section / statute /
effective_date / status / source_file / id，**没有任何适用条件字段**。
所以这里做两件事：

1. 定义结果结构，字段固定为任务要求的最小集；
2. 定义标注结构 ``AnnotationRecord`` 并规定：**只有人工核验过的记录才会被
   ``load_annotations`` 采用**。未经核验的候选标注只落盘成清单（
   ``app.applicability.audit``），绝不进入判定路径——否则等于让程序自己造出
   「哪一条适用于谁」的法律结论，再拿这个结论去判案。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from enum import Enum
from pathlib import Path


class ApplicabilityLevel(str, Enum):
    """五档判定。两处容易混淆的语义在这里钉住：

    - ``NOT_APPLICABLE``（不适用）只能由**硬冲突**得出，本实现里硬冲突只有
      一种：条文正文唯一限定的行为能力档位与题面事实相矛盾；
    - ``INSUFFICIENT``（信息不足）是**默认档**，而不是「不适用」的低配版：
      证据不足时不得据此删除候选（见 ``rerank.apply_rerank``）。
    """

    DIRECT = "直接适用"
    SUPPORTING = "辅助依据"
    POSSIBLE = "可能相关"
    NOT_APPLICABLE = "不适用"
    INSUFFICIENT = "信息不足"


#: 结果必须包含的字段（任务书原文枚举）。测试据此断言结构未走样。
RESULT_FIELDS: tuple[str, ...] = (
    "article_id",
    "applicability",
    "matched_conditions",
    "unmatched_conditions",
    "unknown_conditions",
    "conflicts",
    "evidence",
    "reason",
)


@dataclass(frozen=True)
class ApplicabilityResult:
    """单条条文的适用性判定结果。

    ``evidence`` 只放**可核对的东西**：条文原文片段与题面事实字符串，
    不放「因为它是核心条款」这类无出处的判断。
    """

    article_id: str
    applicability: ApplicabilityLevel
    matched_conditions: tuple[str, ...] = ()
    unmatched_conditions: tuple[str, ...] = ()
    unknown_conditions: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    reason: str = ""

    def to_dict(self) -> dict:
        return {
            "article_id": self.article_id,
            "applicability": self.applicability.value,
            "matched_conditions": list(self.matched_conditions),
            "unmatched_conditions": list(self.unmatched_conditions),
            "unknown_conditions": list(self.unknown_conditions),
            "conflicts": list(self.conflicts),
            "evidence": list(self.evidence),
            "reason": self.reason,
        }

    @property
    def is_adverse(self) -> bool:
        """是否可作为「降权」的依据。只有硬冲突算，信息不足不算。"""
        return self.applicability is ApplicabilityLevel.NOT_APPLICABLE


ANNOTATION_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class AnnotationRecord:
    """人工核验后的条文适用条件标注（兼容结构，当前语料为空）。

    ``source`` 与 ``verified_by`` 都是必填语义：没写依据、没写谁核验的记录
    ``load_annotations`` 一律丢弃。这不是形式主义——一条「第1201条只适用于
    8–18 岁」这样的标注如果没有原文出处，就是本任务明令禁止的那种
    「未经核验就生成的法律结论性元数据」。
    """

    article_id: str
    required_subjects: tuple[str, ...] = ()
    required_scenes: tuple[str, ...] = ()
    excluded_subjects: tuple[str, ...] = ()
    source: str = ""
    verification_status: str = "pending"
    verified_by: str = ""
    notes: str = ""
    schema_version: int = ANNOTATION_SCHEMA_VERSION

    def to_dict(self) -> dict:
        return {
            "article_id": self.article_id,
            "required_subjects": list(self.required_subjects),
            "required_scenes": list(self.required_scenes),
            "excluded_subjects": list(self.excluded_subjects),
            "source": self.source,
            "verification_status": self.verification_status,
            "verified_by": self.verified_by,
            "notes": self.notes,
            "schema_version": self.schema_version,
        }


def _from_dict(d: dict) -> AnnotationRecord:
    return AnnotationRecord(
        article_id=str(d["article_id"]),
        required_subjects=tuple(str(x) for x in d.get("required_subjects") or ()),
        required_scenes=tuple(str(x) for x in d.get("required_scenes") or ()),
        excluded_subjects=tuple(str(x) for x in d.get("excluded_subjects") or ()),
        source=str(d.get("source") or ""),
        verification_status=str(d.get("verification_status") or "pending"),
        verified_by=str(d.get("verified_by") or ""),
        notes=str(d.get("notes") or ""),
        schema_version=int(d.get("schema_version") or ANNOTATION_SCHEMA_VERSION),
    )


def load_annotations(path: str | Path) -> dict[str, AnnotationRecord]:
    """读 JSONL 标注，**只返回已核验的记录**；文件不存在返回空字典。

    坏行（非 JSON、缺 article_id）静默跳过：读标注失败不得让验收层崩掉，
    但也不得让未核验记录混进来——两条规则里「不混进来」是硬的那条。
    """
    p = Path(path)
    if not p.exists():
        return {}
    out: dict[str, AnnotationRecord] = {}
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = _from_dict(json.loads(line))
        except (json.JSONDecodeError, TypeError, KeyError, ValueError):
            continue
        if rec.verification_status != "verified":
            continue
        if not rec.source.strip() or not rec.verified_by.strip():
            continue
        out[rec.article_id] = rec
    return out
