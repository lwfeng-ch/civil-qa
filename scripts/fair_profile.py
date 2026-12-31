"""Shared, opt-in NVIDIA and local ONNX settings for paired evaluation and the demo."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "data/local-hybrid"
MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"
ENDPOINT = "https://integrate.api.nvidia.com/v1"


def profile():
    return dict(
        CIVIL_QA_PROVIDER="openai", CIVIL_QA_API_STYLE="openai",
        CIVIL_QA_BASE_URL=ENDPOINT, CIVIL_QA_MODEL=MODEL,
        CIVIL_QA_FAIR="1", CIVIL_QA_PROMPT="v5", CIVIL_QA_JSON_MODE="1", CIVIL_QA_FC="0",
        CIVIL_QA_CITATION_SELECT="0", CIVIL_QA_COLLAPSE_RESCUE="0", CIVIL_QA_ANSWER_PASSTHROUGH="0",
        CIVIL_QA_MAX_TOKENS="4096", CIVIL_QA_DISABLE_THINKING="1",
        CIVIL_QA_RETRIEVAL_PROFILE="onnx", CIVIL_QA_ONNX_DIR=str(ASSETS / "onnx"),
        CIVIL_QA_ONNX_INDEX_DIR=str(ASSETS / "index"), CIVIL_QA_VECTOR="1", CIVIL_QA_RERANK="1",
        CIVIL_QA_OFFLINE="0", CIVIL_QA_ONNX_RERANK_WEIGHT="0.15", CIVIL_QA_RERANK_CANDIDATES="50",
        CIVIL_QA_ONNX_RERANK_DEPTH="24", CIVIL_QA_CHAPTER_RECALL="0", CIVIL_QA_APPLICABILITY="0",
        CIVIL_QA_BALANCED_SEARCH="1", OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", RAYON_NUM_THREADS="2",
    )


def activate(work: Path):
    """Use isolated stores, never put an API key into the exported settings."""
    work.mkdir(parents=True, exist_ok=True)
    os.environ.update(profile())
    for name in ("AUTH", "SESSIONS", "OBS", "GUARD", "EVAL"):
        os.environ[f"CIVIL_QA_{name}_DB"] = str(work / f"{name}.db")
    os.environ["CIVIL_QA_TRACE_DIR"] = str(work / "traces")
    os.environ["TMPDIR"] = str(work)


def check_config(cfg):
    secret = os.environ.get("NVIDIA_API_KEY")
    if not secret or cfg.llm.api_key != secret or cfg.llm.base_url != ENDPOINT or cfg.llm.model != MODEL:
        raise RuntimeError("Check NVIDIA_API_KEY and NVIDIA endpoint selection")
    if not (cfg.retrieval.vector_enabled and cfg.retrieval.rerank_enabled
            and cfg.retrieval.vector_backend == cfg.retrieval.rerank_backend == "onnx"
            and cfg.retrieval.domain_prior and cfg.retrieval.top_k == 10
            and cfg.llm.disable_thinking and cfg.llm.temperature == 0 and cfg.llm.max_tokens == 4096):
        raise RuntimeError("Unexpected retrieval or generation configuration")
