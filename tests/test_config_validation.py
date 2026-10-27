"""配置校验：未知键、类型不符、越界值必须在启动期失败。

这些用例保护的是同一个故障类型——「配置改了但没生效」。
它比直接崩溃危险，因为系统会带着默认值安静地跑完，只在结果不对时才被发现。
"""
from __future__ import annotations

import pytest

from app.config import ConfigError, load_config, validate_config


def _cfg(tmp_path, text: str):
    p = tmp_path / "cfg.yaml"
    p.write_text(text, encoding="utf-8")
    return load_config(p)


def test_unknown_key_fails_fast(tmp_path):
    with pytest.raises(ConfigError, match=r"未知配置项 verify\.max_ref"):
        _cfg(tmp_path, "verify:\n  max_ref: 5\n")


def test_unknown_key_suggests_closest_match(tmp_path):
    with pytest.raises(ConfigError, match="max_refs"):
        _cfg(tmp_path, "verify:\n  max_ref: 5\n")


def test_unknown_section_fails(tmp_path):
    with pytest.raises(ConfigError, match="未知配置项 retrieve"):
        _cfg(tmp_path, "retrieve:\n  top_k: 5\n")


def test_type_mismatch_fails(tmp_path):
    with pytest.raises(ConfigError, match=r"retrieval\.top_k 需要整数"):
        _cfg(tmp_path, "retrieval:\n  top_k: 'many'\n")


def test_bool_is_rejected_for_int(tmp_path):
    with pytest.raises(ConfigError, match=r"retrieval\.top_k"):
        _cfg(tmp_path, "retrieval:\n  top_k: true\n")


def test_int_field_rejects_bool_even_though_python_allows_it(tmp_path):
    with pytest.raises(ConfigError, match="布尔"):
        _cfg(tmp_path, "loop:\n  max_turns: false\n")


def test_integral_float_is_coerced_to_int(tmp_path):
    cfg = _cfg(tmp_path, "retrieval:\n  top_k: 10.0\n")
    assert cfg.retrieval.top_k == 10
    assert isinstance(cfg.retrieval.top_k, int)


def test_float_field_accepts_int(tmp_path):
    cfg = _cfg(tmp_path, "retrieval:\n  bm25_k1: 2\n")
    assert cfg.retrieval.bm25_k1 == 2.0
    assert isinstance(cfg.retrieval.bm25_k1, float)


def test_zero_top_k_is_rejected(tmp_path):
    with pytest.raises(ConfigError, match=r"retrieval\.top_k 必须 >= 1"):
        _cfg(tmp_path, "retrieval:\n  top_k: 0\n")


def test_zero_max_turns_is_rejected(tmp_path):
    with pytest.raises(ConfigError, match=r"loop\.max_turns"):
        _cfg(tmp_path, "loop:\n  max_turns: 0\n")


def test_max_tokens_over_cap_is_rejected(monkeypatch, tmp_path):
    # 环境变量优先于 YAML（_load_dotenv 会把 .env 注入 os.environ），
    # 所以这里从环境变量这条路径构造越界值，才能稳定触发校验。
    monkeypatch.setenv("CIVIL_QA_MAX_TOKENS", "999999")
    with pytest.raises(ConfigError, match="max_tokens_cap"):
        load_config(tmp_path / "absent.yaml")


def test_zero_is_allowed_where_it_means_unlimited():
    """verify.max_refs=0 表示不限，不能被范围校验误杀。"""
    cfg = load_config()
    cfg.verify.max_refs = 0
    cfg.observability.retain_days = 0
    validate_config(cfg)


def test_env_number_error_is_not_swallowed(monkeypatch, tmp_path):
    monkeypatch.setenv("CIVIL_QA_MAX_TOKENS", "16k")
    with pytest.raises(ConfigError, match="CIVIL_QA_MAX_TOKENS"):
        load_config(tmp_path / "absent.yaml")


def test_env_guard_number_error_is_not_swallowed(monkeypatch, tmp_path):
    monkeypatch.setenv("CIVIL_QA_GUARD_RPM", "many")
    with pytest.raises(ConfigError, match="CIVIL_QA_GUARD_RPM"):
        load_config(tmp_path / "absent.yaml")


def test_repo_config_is_valid():
    """仓库自带的 config.yaml 必须能通过校验——这是回归保护。"""
    cfg = load_config()
    validate_config(cfg)
    assert cfg.retrieval.top_k >= 1
    assert cfg.llm.max_tokens <= cfg.llm.max_tokens_cap
