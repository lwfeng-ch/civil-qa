"""证据池：跨轮累计、按条文 ID 去重，是验收与引用组装的唯一数据源。"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..corpus.parser import Article


@dataclass
class Evidence:
    id: str
    law: str
    article_no: int
    article_no_cn: str
    text: str
    query: str
    round: int
    score: float
    source: str = ""
    status: str = ""

    @classmethod
    def from_article(cls, art: Article, query: str, rnd: int, score: float, source: str) -> "Evidence":
        return cls(
            id=art.id,
            law=art.law,
            article_no=art.article_no,
            article_no_cn=art.article_no_cn,
            text=art.text,
            query=query,
            round=rnd,
            score=score,
            source=source,
            status="" if getattr(art, "_invalid_source", False) else getattr(art, "status", ""),
        )

    def render(self, max_chars: int = 1200) -> str:
        body = self.text if len(self.text) <= max_chars else self.text[:max_chars] + "……（截尾）"
        return f'<evidence id="{self.id}">\n{body}\n</evidence>'


@dataclass
class EvidencePool:
    items: dict[str, Evidence] = field(default_factory=dict)

    def add_many(self, evs: list[Evidence]) -> int:
        new = 0
        for e in evs:
            if e.id not in self.items:
                self.items[e.id] = e
                new += 1
        return new

    @property
    def ids(self) -> set[str]:
        return set(self.items)

    def __len__(self) -> int:
        return len(self.items)

    def render_all(self, max_chars: int = 1200, limit: int = 20) -> str:
        evs = sorted(self.items.values(), key=lambda e: (-e.score, e.article_no))[:limit]
        return "\n".join(e.render(max_chars) for e in evs)

    def id_list(self) -> list[str]:
        return [e.id for e in sorted(self.items.values(), key=lambda x: x.article_no)]
