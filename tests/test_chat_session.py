"""多轮会话管理：历史窗口、会话列表与删除、提示词多轮章节。

覆盖点：
- R1 历史回填轮数由 config 决定，不再写死 5 轮；
- R2 会话可列出、可删除，越权一律 404；
- R3 多轮指令只进 v4，v1/v2/v3 保持原样以便复现历史版本。
"""
import pytest
from fastapi.testclient import TestClient

from app.loop.engine import RunResult


class _FakeEngine:
    """只记录收到的 history，不跑循环、不出网。"""

    def __init__(self, sink: list) -> None:
        self.sink = sink

    def run(self, question, session_id=None, history=None, on_event=None):
        self.sink.append(list(history or []))
        return RunResult(status="passed", answer="测试答案", rounds=1, tokens=1, session_id=session_id)


def test_history_turns_follows_config(monkeypatch):
    """配置改成 3，回填轮数就必须是 3 —— 之前硬编码 5 时这条会挂。"""
    import app.api.chat as chat_api
    from app.api.runtime import cfg

    monkeypatch.setattr(cfg().loop, "history_pairs", 3)
    assert chat_api._history_turns() == 3


@pytest.mark.parametrize("pairs, want", [(999, 50), (60, 50), (0, 1), (-5, 1)])
def test_history_turns_clamped(monkeypatch, pairs, want):
    """这个数直接乘进 messages，配置写错一个零不能把上下文撑爆。"""
    import app.api.chat as chat_api
    from app.api.runtime import cfg

    monkeypatch.setattr(cfg().loop, "history_pairs", pairs)
    assert chat_api._history_turns() == want


def test_chat_history_window_uses_config(monkeypatch, anon_client):
    """端到端：窗口 2 对时，第 4 轮只应回填最近 4 条消息。"""
    import app.api.chat as chat_api
    from app.api.runtime import cfg

    monkeypatch.setattr(cfg().loop, "history_pairs", 2)
    sink: list = []
    monkeypatch.setattr(chat_api, "make_engine", lambda mode, overrides=None: _FakeEngine(sink))

    sid = None
    for i in range(4):
        r = anon_client.post("/api/chat", json={"question": f"问题{i}", "session_id": sid, "mode": "normal"})
        assert r.status_code == 200, r.text
        sid = r.json()["session_id"]

    assert len(sink) == 4
    assert len(sink[0]) == 0          # 首轮无历史
    assert len(sink[-1]) == 4         # 第 4 轮：库里 6 条，窗口 2 对只取 4 条


def test_sessions_list_and_delete(anon_client):
    r = anon_client.post("/api/chat", json={"question": "房东不退押金怎么办", "mode": "normal"})
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]

    ids = [s["id"] for s in anon_client.get("/api/chat/sessions").json()["sessions"]]
    assert sid in ids, "新会话必须出现在列表里，否则前端抽屉是空的"

    d = anon_client.delete(f"/api/chat/session?session_id={sid}")
    assert d.status_code == 200
    assert d.json()["ok"] is True

    ids = [s["id"] for s in anon_client.get("/api/chat/sessions").json()["sessions"]]
    assert sid not in ids
    assert anon_client.get(f"/api/chat/session?session_id={sid}").status_code == 404


def test_delete_session_of_other_owner_is_404(anon_client):
    """换一个匿名身份来删：必须 404，且不能泄露会话是否存在。"""
    from app.api.server import app

    r = anon_client.post("/api/chat", json={"question": "定金和订金有什么区别", "mode": "normal"})
    sid = r.json()["session_id"]

    other = TestClient(app)  # 无 cookie → 中间件分配新的匿名 owner
    assert other.delete(f"/api/chat/session?session_id={sid}").status_code == 404
    assert other.get(f"/api/chat/session?session_id={sid}").status_code == 404
    # 原属主不受影响
    assert anon_client.get(f"/api/chat/session?session_id={sid}").status_code == 200


def test_delete_unknown_session_is_404(anon_client):
    assert anon_client.delete("/api/chat/session?session_id=nope").status_code == 404


def test_prompt_multi_turn_section_only_in_v4():
    from app.loop.protocol import build_system_prompt

    assert "## 七、多轮上下文" in build_system_prompt("v4")
    for v in ("v1", "v2", "v3"):
        assert "## 七、多轮上下文" not in build_system_prompt(v), f"{v} 必须保持原样以便复现"

# 本模块整体依赖真实语料索引与语料库（`data/index/*` 被 gitignore，可由
# `python -m app.cli ingest` 重建）：干净克隆里缺 articles.jsonl / corpus.db，
# 走检索或条文查询的用例会抛 FileNotFoundError / sqlite3.OperationalError。
# 那不是「契约被破坏」而是「环境缺前置」——契约违规必须红，环境缺前置应 skip。
# 故整模块声明 index_ready：无索引时 skip，有索引时照常全跑（本地与 CI 一致）。
pytestmark = pytest.mark.usefixtures("index_ready")
