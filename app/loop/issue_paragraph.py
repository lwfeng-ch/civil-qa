"""Resolve a literal source attribution within one paragraph of the delivered draft."""
from __future__ import annotations

import re

from ..verify.anchor import extract_refs


def _citations(answer):
    result = []
    paragraph = 0
    for part in re.split(r"([。！？!?；;\n]+)", answer):
        if re.fullmatch(r"[。！？!?；;\n]+", part):
            paragraph += int("\n" in part)
        else:
            result.append((paragraph, {ref.id for ref in extract_refs(part) if ref.id}))
    return result


def reconcile(answer: str, findings: list[dict]) -> tuple[list[dict], list[dict]]:
    """Only the nearest unambiguous citation can cover an otherwise uncited statement."""
    retained: list[dict] = []
    linked: list[dict] = []
    sentences = _citations(answer)
    for finding in findings:
        references = finding.get("candidates", [])
        index = finding.get("clause", 0) - 1
        if finding["reason"] != "uncited" or len(references) != 1 or not 0 <= index < len(sentences):
            retained.append(finding)
            continue
        paragraph, current = sentences[index]
        matching = False
        if not current:
            for distance in (1, 2, 3):
                nearest = set()
                for other in (index - distance, index + distance):
                    if 0 <= other < len(sentences) and sentences[other][0] == paragraph:
                        nearest.update(sentences[other][1])
                if nearest:
                    matching = nearest == {references[0]}
                    break
        (linked if matching else retained).append(finding)
    return retained, linked
