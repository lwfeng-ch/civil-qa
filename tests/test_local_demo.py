"""演示实例不得读取普通实例的轨迹或覆盖它的配置。"""
import json

from app.api import admin


def test_trace_index_uses_append_order_and_current_question(monkeypatch, tmp_path):
    monkeypatch.setenv("CIVIL_QA_TRACE_DIR", str(tmp_path))
    rows = [
        dict(event="start", session="old", ts=0, question="久远的长任务"),
        dict(event="start", session="new", ts=0, question="上一问"),
        dict(event="final", session="new", ts=0.5, status="pass", rounds=2),
        dict(event="final", session="old", ts=78.4, status="pass", rounds=7),
        dict(event="start", session="new", ts=0, question="追问"),
        dict(event="blocked", session="new", ts=0.01),
    ]
    (tmp_path / "traces.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf8")
    record, = admin.traces(limit=1)["sessions"]
    assert record["session"] == "new" and record["question"] == "追问"
    assert record["status"] == "blocked" and record["rounds"] == 0
    assert record["events"] == 4 and record["turns"] == 2 and record["last_ts"] == 0.01


def test_admin_traces_follow_writer_directory(admin_client, monkeypatch, tmp_path):
    monkeypatch.setattr(admin, "ROOT", tmp_path)
    for name in ("logs", "demo"):
        directory = tmp_path / name
        directory.mkdir()
        record = {"session": name, "event": "start", "question": name}
        (directory / "traces.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")

    monkeypatch.setenv("CIVIL_QA_TRACE_DIR", str(tmp_path / "demo"))
    result = admin_client.get("/api/traces").json()
    assert [s["session"] for s in result["sessions"]] == ["demo"]
    assert admin_client.get("/api/trace?session=logs").status_code == 404
    assert admin_client.get("/api/trace?session=demo").json()["events"][0]["question"] == "demo"

    monkeypatch.delenv("CIVIL_QA_TRACE_DIR")
    assert admin_client.get("/api/trace?session=logs").status_code == 200


def test_local_demo_cannot_persist_config(admin_client, monkeypatch, tmp_path):
    monkeypatch.setattr(admin, "ROOT", tmp_path)
    monkeypatch.setenv("CIVIL_QA_LOCAL_DEMO", "1")
    previous = admin_client.get("/api/config").json()
    payload = {"patch": {"loop.max_turns": previous["loop"]["max_turns"] + 1}, "persist": True}
    assert admin_client.put("/api/config", json=payload).status_code == 409
    assert admin_client.get("/api/config").json() == previous
    assert not (tmp_path / "config.yaml").exists()
