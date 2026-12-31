from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from app.chat.store import ChatStore


@pytest.fixture
def feedback(tmp_path, monkeypatch):
    from app.api import evaluation, runtime
    from app.eval_worker import Workbench

    chats = ChatStore(tmp_path / "sessions.db")
    monkeypatch.setitem(runtime._state, "store", chats)
    monkeypatch.setenv("CIVIL_QA_EVAL_DB", str(tmp_path / "eval.db"))
    workbench = Workbench()
    monkeypatch.setattr(evaluation, "service", lambda: workbench)
    try:
        yield chats, workbench
    finally:
        workbench.shutdown()


def test_revision_resets_review_and_preserves_history(tmp_path):
    store = ChatStore(tmp_path / "chat.db")
    sid = store.create("匿名", "a_1")
    mid = store.append_pair(sid, "联系方式 13900001111", "已收到", [], {"status": "passed"})
    args: dict = dict(message_id=mid, session_id=sid, owner_id="a_1", rating=-1)
    fid = store.add_feedback(**args, reason="wrong_article")
    assert store.review_feedback(fid, "accepted", "u:5", revision=1, review_note="已核对")
    assert store.add_feedback(**args, reason="wrong_article") == fid
    assert store.messages(sid)[1]["feedback"]["review_status"] == "accepted"
    store.migrate_owner("a_1", "u:2")
    with pytest.raises(LookupError):
        store.add_feedback(**args)
    args["owner_id"] = "u:2"
    assert store.add_feedback(**args, reason="missing_info") == fid
    fb = store.messages(sid)[1]["feedback"]
    assert fb["revision"] == 2 and fb["review_status"] == "open" and not fb["review_note"]
    with pytest.raises(ValueError):
        store.review_feedback(fid, "accepted", "u:5", revision=1)
    with pytest.raises(ValueError, match="新版本"):
        store.review_feedback(fid, "accepted", "u:5")
    assert store.feedback_export() == []
    row = store.list_feedback()[0]
    assert row["history"][0]["review_note"] == "已核对" and "13900001111" not in str(row)
    assert store.delete(sid)
    assert not store.list_feedback()
    with store._conn() as c:
        assert not c.execute("SELECT * FROM feedback_history").fetchall()
    with pytest.raises(LookupError):
        store.append_pair(sid, "问题", "迟到的回答")


def send_feedback(client):
    reply = client.post("/api/chat", json={"mode": "normal", "question": "定金和订金有什么区别？"})
    assert reply.status_code == 200
    message = reply.json()
    data = dict(session_id=message["session_id"], message_id=message["message_id"], rating=-1, reason="wrong_article")
    result = client.post("/api/chat/feedback", json=data)
    assert result.status_code == 200
    return result.json()["id"], data


@pytest.mark.usefixtures("index_ready")
def test_review_to_regression_and_private_snapshot(feedback, anon_client, admin_client, monkeypatch):
    from app.auth.deps import auth_store

    chats, ev = feedback
    fid, post = send_feedback(anon_client)
    url = f"/api/feedback/{fid}"
    regression = url + "/regression"
    payload = dict(revision=1, confirmed=True, category="single", question="定金问题",
                   standard_answer="核对支付的款项性质。", key_points="款项性质", gold_articles=["《民法典》#第586条"])
    assert anon_client.get("/api/feedback").status_code in {401, 403}
    assert anon_client.post(regression, json=payload).status_code in {401, 403}
    assert admin_client.post(regression, json=payload).status_code == 409
    ack = admin_client.patch(url, json=dict(status="accepted", revision=1, review_note="已登记 13900001111"))
    assert ack.status_code == 200, ack.text
    assert admin_client.patch(url, json=dict(status="rejected", revision=1)).status_code == 409
    history = anon_client.get("/api/chat/session", params={"session_id": post["session_id"]}).json()
    state = history["messages"][-1]["feedback"]
    assert state["review_status"] == "accepted" and "13900001111" not in str(state)
    for field, val in (("confirmed", False), ("gold_articles", []), ("gold_articles", ["《民法典》#第9999条"]),
                       ("question", "我的电话是13900001111")):
        assert admin_client.post(regression, json={**payload, field: val}).status_code in {400, 422}
    first = admin_client.post(regression, json=payload)
    assert first.status_code in {200, 201}, first.text
    meta = first.json()
    assert meta["created"] is True
    second = admin_client.post(regression, json=payload).json()
    assert second["set_id"] == meta["set_id"] and not second["created"]
    assert admin_client.post(regression, json=dict(payload, question="不同版本")).status_code == 409
    row = admin_client.get("/api/feedback?status=accepted").json()["items"][0]
    assert row["regression"]["set_id"] == meta["set_id"] and row["question"] and row["answer"]
    imported = admin_client.get(f"/api/eval/sets/{meta['set_id']}").json()["items"][0]
    assert imported["question"] == payload["question"] and imported["gold_articles"] == payload["gold_articles"]
    start = admin_client.post("/api/eval/runs", json={
        "set_id": meta["set_id"], "version": meta["version"], "mode": "normal", "request_id": str(uuid4()),
    })
    assert start.status_code == 202, start.text
    ev.thread.join(30)
    run_id = start.json()["id"]
    result = admin_client.get(f"/api/eval/runs/{run_id}").json()
    assert result["run"]["status"] == "completed" and result["run"]["driver"] == "fake"
    lookup = f"/api/feedback?status=all&feedback_id={fid}"
    link = admin_client.get(lookup).json()["items"][0]["regression"]
    assert link["run_status"] == "completed" and link["run_id"] == run_id
    assert link["ok"] == result["rows"][0]["ok"] and link["driver"] == "fake"
    with monkeypatch.context() as m:
        m.setattr(auth_store(), "resolve_session_with_idle", lambda *a, **kw: {"id": 2058, "role": "admin"})
        assert admin_client.get(lookup).json()["items"][0]["regression"] is None
        m.setattr(auth_store(), "role_permissions", lambda role: frozenset({"admin.feedback"}))
        assert admin_client.post(regression, json=payload).status_code == 403
        assert admin_client.get(lookup).json()["items"][0]["trace_id"] is None
    assert anon_client.post("/api/chat/feedback", json=dict(post, rating=1)).status_code == 200
    assert admin_client.post(regression, json=payload).status_code == 409
    assert chats.messages(post["session_id"])[-1]["feedback"]["review_status"] == "open"
    assert admin_client.get(f"/api/eval/sets/{meta['set_id']}").status_code == 200


def test_racing_edits_and_reviews_preserve_version(feedback):
    chats, _ = feedback
    sid = chats.create("甲", "a_1")
    mid = chats.append_pair(sid, "问题", "答复")
    fid = chats.add_feedback(session_id=sid, message_id=mid, owner_id="a_1", rating=-1)

    def review(index):
        try:
            return chats.review_feedback(fid, "accepted", f"u:{index}", revision=1)
        except ValueError:
            return False

    with ThreadPoolExecutor(max_workers=3) as pool:
        assert sum(pool.map(review, [1, 2, 3])) == 1
    assert len(chats.feedback_export()) == 1


def test_unassigned_history_cannot_be_claimed_by_chat_api(feedback, admin_client):
    chats, _ = feedback
    sid = chats.create("旧历史", "")
    assert not chats.owns(sid, "u:1", personal_only=True)
    assert admin_client.get("/api/chat/session", params={"session_id": sid}).status_code == 404
    assert admin_client.post("/api/chat/jobs", json={
        "question": "新一问", "session_id": sid, "request_id": str(uuid4())
    }).status_code == 404
    assert admin_client.delete("/api/chat/session", params={"session_id": sid}).status_code == 404
    assert chats.exists(sid)


def test_pair_pointer_beats_interleaved_question(feedback):
    chats, _ = feedback
    sid = chats.create("甲", "a_1")
    first = chats.append(sid, "user", "第一问")
    chats.append(sid, "user", "第二问")
    mid = chats.append(sid, "assistant", "第一答", meta=dict(user_message_id=first))
    fid = chats.add_feedback(session_id=sid, message_id=mid, owner_id="a_1", rating=-1)
    assert chats.list_feedback()[0]["question"] == "第一问"
    assert chats.review_feedback(fid, "accepted", "u:1")
    assert chats.feedback_export()[0]["question"] == "第一问"


def test_concurrent_regression_and_retry_after_link_failure(feedback):
    from app.quality_feedback import build_regression

    chats, bench = feedback
    sid = chats.create("甲", "a_1")
    mid = chats.append_pair(sid, "分析", "答复")
    fid = chats.add_feedback(session_id=sid, message_id=mid, owner_id="a_1", rating=-1)
    assert chats.review_feedback(fid, "accepted", "u:1")

    def submit():
        return build_regression(chats, bench.store, 1, fid, 1, [{"id": "FB1R1", "question": "分析"}])

    with ThreadPoolExecutor(max_workers=3) as pool:
        replies = [f.result() for f in [pool.submit(submit) for _ in range(3)]]
    assert sum(r["created"] for r in replies) == 1
    assert len({r["set_id"] for r in replies}) == 1
    with chats._conn() as db:
        db.execute("DELETE FROM feedback_sets")
    assert not submit()["created"]
    assert len(bench.store.sets(1)) == 2  # Built-in set and one private snapshot.
    assert chats.delete(sid)
    assert len(bench.store.sets(1)) == 2
    with chats._conn() as db:
        assert not db.execute("SELECT * FROM feedback_sets").fetchall()
