from hashlib import sha256
import json

import pytest

from scripts import summarize_nim_screen as screen


def save(path, data):
    raw = (data if isinstance(data, str) else json.dumps(data)).encode()
    path.write_bytes(raw)
    return sha256(raw).hexdigest()


@pytest.fixture
def trial(tmp_path, monkeypatch):
    # 全部为合成记录，真实端点、密钥和实验文件都不需要。
    for name in ("WORK", "DATA", "REG", "ORDER", "REPORT"):
        monkeypatch.setattr(screen, name, tmp_path if name == "WORK" else tmp_path / name)
    ids = ["T92", "T91", "T18", "T43"]
    models = ["base", "z", "b", "a", "err", "bad", "slow", "slower"]
    selected = ["base", "a", "b"]
    gold = ["ref1", "ref2"]
    dataset = "\n".join(json.dumps(dict(id=qid, gold_articles=gold)) for qid in ids)
    settings = dict(models=models, ids=ids, registration=save(screen.REG, "reg"),
                    dataset=save(screen.DATA, dataset), catalog=save(tmp_path / "catalog.json", models))
    monkeypatch.setattr(screen, "ORDER_SHA", save(screen.ORDER, "order"))
    monkeypatch.setattr(screen, "SETTINGS_SHA", save(tmp_path / "settings.json", settings))
    save(tmp_path / "selection.json", selected)
    for i, model in enumerate(models):
        ok = i not in (4, 5)
        call = dict(http=200, input=9, output=1, tool="submit_plan" if ok else "", valid=ok)
        if i == 4:
            call.update(http=None, input=0, output=0)
        save(tmp_path / f"probe-{i}.json", dict(model=model, passed=ok, calls=[call],
             status="ok" if ok else "transport" if i == 4 else "invalid", seconds=(9, 1, 1, 1, 0, 0, 2, 3)[i]))
    for i, model in enumerate(selected):
        for j, qid in enumerate(ids):
            cited = [gold, ["other", "ref1"], [], []][j]
            calls = [dict(http=200, input=3 - i, output=1)]
            if j == 3:
                calls.append(dict(http=None, input=0, output=0))
            save(tmp_path / f"qa-{i}-{qid}.json", dict(
                id=qid, model=model, status=("passed", "passed", "give_up", "transport")[j],
                hits=(2, 1, 0, 0)[j], cited=len(cited), gold=2, citations=cited,
                calls=calls, seconds=0.5, checks=["pass"] if cited else [], searches=1))
    return tmp_path


def test_frozen_selection_rotation_failures_and_ranking(trial):
    r = screen.summarize()
    assert r["selected"] == ["base", "a", "b"]
    assert [g["model"] for g in r["groups"]] == ["b", "a", "base"]
    assert [g["rank"] for g in r["groups"]] == [1, 2, 3]
    assert r["token_tiebreak"] and r["attempts"] == 23
    assert r["probe_usage"]["tokens"] == 70
    assert r["qa_usage"]["tokens"] == 36
    assert r["qa_usage"]["http"] == {"200": 12, "unknown": 3}
    g = r["groups"][0]
    assert [row["id"] for row in g["rows"]] == g["order"] == ["T18", "T43", "T92", "T91"]
    assert [row["status"] for row in g["rows"]] == ["give_up", "transport", "passed", "passed"]
    assert (g["passed"], g["full"], g["hits"], g["recall"], g["precision"]) == (2, 1, 3, 0.375, 0.375)
    md = screen.markdown(r)
    assert "无状态码" in md and "未知" in md and "（部分）" in md


@pytest.mark.parametrize("change", [dict(input=0), dict(output=None), dict(usage_error=True)])
def test_missing_usage_keeps_partial_count_and_disables_tiebreak(trial, change):
    path = trial / "qa-2-T43.json"
    row = json.loads(path.read_bytes())
    row["calls"][0].update(change)
    save(path, row)
    r = screen.summarize()
    assert r["qa_usage"]["missing_usage"] == 1
    assert r["qa_usage"]["tokens"] == (36 if "usage_error" in change else 35)
    assert not r["token_tiebreak"]
    assert [g["rank"] for g in r["groups"]] == [1, 1, 1]
    assert "取消用量决胜" in screen.markdown(r)


def test_primary_metrics_take_priority_over_usage():
    groups = [dict(passed=p, full=f, hits=h, usage=dict(tokens=t))
              for p, f, h, t in ((2, 2, 5, 1), (3, 0, 4, 2), (3, 1, 2, 3), (3, 1, 3, 4))]
    screen.rank(groups, True)
    assert [g["usage"]["tokens"] for g in groups] == [4, 3, 2, 1]


@pytest.mark.parametrize("name", ["settings.json", "catalog.json", "DATA", "REG", "ORDER", "selection.json"])
def test_frozen_sources_and_selection_checked(trial, name):
    save(trial / name, ["base", "b", "a"])
    with pytest.raises(ValueError, match="不符"):
        screen.summarize()


@pytest.mark.parametrize("change", [dict(hits=0), dict(gold=1), dict(cited=0), dict(id="wrong"),
                                    dict(model="wrong"), dict(citations=["ref1", "ref1"]), dict(status="give_up"),
                                    dict(calls=[dict(http=None)]), dict(calls=[dict(http=200)] * 7),
                                    dict(checks=["smalltalk"]), dict(calls=[dict(http=200, content="unexpected")])])
def test_reject_bad_question_records(trial, change):
    path = trial / "qa-0-T92.json"
    save(path, dict(json.loads(path.read_bytes()), **change))
    with pytest.raises(ValueError):
        screen.summarize()


def test_chain_partial_can_be_an_accepted_verdict(trial):
    path = trial / "qa-0-T92.json"
    save(path, dict(json.loads(path.read_bytes()), checks=["chain_partial"]))
    groups = {g["model"]: g for g in screen.summarize()["groups"]}
    assert groups["base"]["passed"] == 2


def test_no_final_ranking_when_incomplete(trial, capsys):
    (trial / "qa-0-T92.json").rename(trial / "pending")
    screen.main([])
    assert "暂不排名" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        screen.main(["--write"])
    assert not list(trial.glob("REPORT.*"))


def test_preview_exclusive_write_and_byte_verification(trial, capsys):
    screen.main([])
    assert not list(trial.glob("REPORT.*"))
    md = capsys.readouterr().out
    screen.main(["--write"])
    assert (trial / "REPORT.md").read_bytes() == md.encode()
    screen.main(["--check"])
    with pytest.raises(SystemExit):
        screen.main(["--write"])
    save(trial / "REPORT.json", {})
    with pytest.raises(SystemExit):
        screen.main(["--check"])
    assert (trial / "REPORT.json").read_bytes() == b"{}"
