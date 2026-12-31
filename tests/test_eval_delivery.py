from types import SimpleNamespace

import pytest

from app.eval import evaluate_item


@pytest.mark.parametrize("multi", [False, True])
def test_save_masked_delivery_preserves_scoring_and_incomplete_turns(tmp_path, monkeypatch, multi):
    item = dict(id="X", category="multi" if multi else "single", question="联系我 13900001111",
                gold_articles=["《示例法》#第1条"], key_points=[], answerable=True)
    if multi:
        item["turns"] = [item["question"], "补充材料发至 qa@example.org"]

    def run(question, **kwargs):
        failed = multi and not kwargs.get("history")
        return SimpleNamespace(status="give_up" if failed else "passed", checks=[], rounds=1, tokens=3,
                               elapsed_s=0.02, answer="暂缓作答" if failed else "已核对 13900001111",
                               citations=[] if failed else [SimpleNamespace(article_id="《示例法》#第1条")])

    def evaluate():
        return evaluate_item(item, SimpleNamespace(run=run), "none", tmp_path, True)

    monkeypatch.delenv("CIVIL_QA_TURN_EVIDENCE", raising=False)
    old, judge = evaluate()
    assert "turn_details" not in old
    monkeypatch.setenv("CIVIL_QA_TURN_EVIDENCE", "1")
    new, judge2 = evaluate()
    assert judge == judge2
    details = new["turn_details"]
    assert "13900001111" not in str(new) and "qa@example.org" not in str(new)
    assert new["answer"] == details[-1]["answer"] == "已核对 [手机号]"
    assert details[-1]["citations"] == new["citations"] == old["citations"]
    assert details[0]["question"] == "联系我 [手机号]"
    assert new["all_turns_passed"] is (not multi)
    if multi:
        assert len(details) == 2 and details[-1]["question"] == "补充材料发至 [邮箱]"
        assert details[0]["answer"] == "暂缓作答"
        assert details[0]["status"] == "give_up" and details[0]["citations"] == []
    else:
        assert len(details) == 1


def test_interrupted_delivery_records_failed_prompt_without_error_text(tmp_path, monkeypatch):
    monkeypatch.setenv("CIVIL_QA_TURN_EVIDENCE", "1")
    monkeypatch.setenv("CIVIL_QA_ANSWER_SHAPE", "1")
    monkeypatch.setenv("CIVIL_QA_FAIR", " Yes ")
    monkeypatch.setenv("CIVIL_QA_API_KEY", "hidden-test-key")
    item = dict(id="X", category="multi", turns=["第一问", "地址 qa@example.org", "未执行"],
                gold_articles=[], key_points=[], answerable=True)

    def run(question, **kwargs):
        if kwargs.get("history"):
            raise RuntimeError("private-error")
        return SimpleNamespace(status="passed", checks=[], rounds=1, tokens=3, elapsed_s=0.02,
                               answer="第一答", citations=[])

    row, _ = evaluate_item(item, SimpleNamespace(run=run), "none", tmp_path, False)
    assert not row["all_turns_passed"] and len(row["turn_details"]) == 2
    assert row["turn_details"][1] == dict(question="地址 [邮箱]", status="error", answer=None, citations=[])
    assert row["experiment_flags"]["CIVIL_QA_ANSWER_SHAPE"] is True
    assert row["experiment_flags"]["CIVIL_QA_FAIR"] is True
    assert "hidden-test-key" not in str(row) and "private-error" not in str(row)


def test_capture_repair_has_no_body_or_empty_markers():
    from app.eval_worker import Capture

    def run(question, on_event):
        for kind, layer in (("decision", ""), ("force_answer", "answer_shape")):
            on_event({"event": kind, "tool": "submit_answer", "args": {"answer": "草稿"}, "repair_layer": layer})
        on_event({"event": "final", "status": "pass"})
        return SimpleNamespace(status="passed", rounds=2, tokens=3, elapsed_s=0.1, answer="已交付", citations=[])

    capture = Capture(lambda: SimpleNamespace(run=run))
    capture.run("提问")
    events = capture.turns[0]["events"]
    assert "repair_layer" not in events[0]["fields"] and "草稿" not in str(events)
    assert events[1]["fields"]["repair_layer"] == "answer_shape"


def test_profile_rejects_experiment_drift_and_restores_original(monkeypatch):
    from app import eval_worker
    from app.config import Config

    monkeypatch.setattr(eval_worker.runtime, "cfg", Config)
    monkeypatch.setattr(eval_worker, "check_retrieval", lambda _: None)
    for flag in ("FAIR", "GROUNDED", "FOCUSED"):
        monkeypatch.setenv("CIVIL_QA_" + flag, "1")
    options = ["BASIS_RETRY", "ANSWER_SHAPE", "RANKED_BRIEF", "TURN_EVIDENCE", "MONEY_FORMAT", "MONEY_CONFLICT"]
    for flag in options:
        monkeypatch.delenv("CIVIL_QA_" + flag, raising=False)
    cfg, original = eval_worker.execution_config("normal")
    legacy = {name: {k: v for k, v in vars(getattr(cfg, name)).items() if "key" not in k and "secret" not in k}
              for name in ("llm", "retrieval", "loop", "verify", "nvidia")}
    assert original == eval_worker.version(legacy)
    profiles = {original}
    for flag in options:
        monkeypatch.setenv("CIVIL_QA_" + flag, "1")
        profiles.add(eval_worker.execution_config("normal")[1])
        monkeypatch.setenv("CIVIL_QA_" + flag, "0")
    assert len(profiles) == 1 + len(options)
    assert eval_worker.execution_config("normal")[1] == original
