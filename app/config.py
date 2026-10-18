"""配置加载：YAML 为唯一事实源，环境变量可覆盖敏感项与运行模式。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config.yaml"


@dataclass
class CorpusConfig:
    raw_dir: str = "data/raw/minfadian"
    index_dir: str = "data/index"
    law_name: str = "中华人民共和国民法典"
    law_abbr: str = "民法典"
    effective_date: str = "2021-01-01"
    expected_total: int = 1260


@dataclass
class RetrievalConfig:
    top_k: int = 8
    rrf_k: int = 60
    bm25_k1: float = 1.5
    bm25_b: float = 0.75
    vector_enabled: bool = False
    vector_model: str = "BAAI/bge-small-zh-v1.5"
    article_boost: float = 3.0
    domain_prior: bool = True
    rerank_enabled: bool = False
    rerank_model: str = "BAAI/bge-reranker-base"


@dataclass
class LoopConfig:
    max_turns: int = 8
    wall_time_s: float = 300.0
    token_budget: int = 60000
    action_budget: int = 10
    doom_repeats: int = 2
    no_progress_rounds: int = 2
    max_plan_queries: int = 4
    observation_max_chars: int = 1200
    verify_max_retries: int = 2


@dataclass
class LLMConfig:
    provider: str = "fake"  # fake | openai
    base_url: str = "https://api.deepseek.com/v1"
    model: str = "deepseek-chat"
    api_key: str = ""
    temperature: float = 0.0
    timeout_s: float = 60.0


@dataclass
class VerifyConfig:
    max_citations: int = 8
    number_anchor: bool = True
    article_anchor: bool = True
    repeal_guard: bool = True


@dataclass
class Config:
    corpus: CorpusConfig = field(default_factory=CorpusConfig)
    retrieval: RetrievalConfig = field(default_factory=RetrievalConfig)
    loop: LoopConfig = field(default_factory=LoopConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    verify: VerifyConfig = field(default_factory=VerifyConfig)

    @property
    def index_path(self) -> Path:
        return ROOT / self.corpus.index_dir / "articles.jsonl"

    @property
    def bm25_path(self) -> Path:
        return ROOT / self.corpus.index_dir / "bm25.pkl"

    @property
    def vectors_path(self) -> Path:
        return ROOT / self.corpus.index_dir / "vectors.npy"

    @property
    def db_path(self) -> Path:
        return ROOT / self.corpus.index_dir / "corpus.db"


def _apply(obj: Any, data: dict) -> None:
    for k, v in (data or {}).items():
        if not hasattr(obj, k):
            continue
        cur = getattr(obj, k)
        if hasattr(cur, "__dataclass_fields__") and isinstance(v, dict):
            _apply(cur, v)
        else:
            setattr(obj, k, v)


def load_config(path: str | Path | None = None) -> Config:
    cfg = Config()
    p = Path(path) if path else DEFAULT_CONFIG
    if p.exists():
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        _apply(cfg, data)
    # 环境变量优先级最高，便于实验期切模型而不改文件
    cfg.llm.api_key = os.getenv("CIVIL_QA_API_KEY", cfg.llm.api_key)
    cfg.llm.base_url = os.getenv("CIVIL_QA_BASE_URL", cfg.llm.base_url)
    cfg.llm.model = os.getenv("CIVIL_QA_MODEL", cfg.llm.model)
    cfg.llm.provider = os.getenv("CIVIL_QA_PROVIDER", cfg.llm.provider)
    return cfg
