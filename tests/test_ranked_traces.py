from hashlib import sha256
import json
from zipfile import ZipFile

import pytest

from scripts.audit_ranked_traces import assess, check_alignment, classify, split_turns, verify_replay


def test_missing_is_partitioned_even_with_citations_outside_the_list():
    parts = classify(set("abcdef"), set("bcdef"), set("cdef"), set("df"), set("ef"))
    assert parts == {"not_retrieved": ["a"], "not_kept": ["b"], "not_listed": ["c"], "listed_unused": ["d"]}


def test_no_cross_session_or_silent_truncation():
    events = [dict(event="start", seq=1, session="a"), dict(event="final", seq=2, session="a")]
    assert list(split_turns(events * 2)) == [events, events]
    for broken in (events[:1], events[1:], [events[0], dict(events[1], session="b")],
                   [events[0], dict(events[1], seq=3)]):
        with pytest.raises(ValueError):
            list(split_turns(broken))


def test_check_block_before_combining_turns():
    first = [dict(event="search", hits=["a"]), dict(event="observation", kept=["a"])]
    second = [dict(event="search", hits=["b"]), dict(event="observation", kept=["b"])]
    check_alignment(first + second, ["a"])
    with pytest.raises(ValueError, match="当块"):
        check_alignment(first + [second[0], first[1]], ["a"])
    with pytest.raises(ValueError, match="当问"):
        check_alignment(second, ["a"])


def test_assess_rejects_earlier_user_turn_as_source():
    detail = dict(question="追问", citations=["a"])
    record = dict(row=dict(turn_details=[detail], gold=["a"], citations=["a"]),
                  mode="baseline", turns=[{}])
    events = [dict(event="start", question="追问"), dict(event="search", hits=["b"])]
    with pytest.raises(ValueError, match="当问"):
        assess(record, iter([events]), {})


@pytest.fixture
def frozen_replay(tmp_path):
    files = {"app/selector.py": b"raise RuntimeError('archive executed')", "app/engine.py": b"pass"}
    root, archive = tmp_path / "live", tmp_path / "archive"
    (root / "app").mkdir(parents=True)
    archive.mkdir()
    app = sha256()
    with ZipFile(archive / "app-sources.zip", "x") as bundle:
        for path, data in files.items():
            (root / path).write_bytes(data)
            bundle.writestr(path, data)
            app.update(path.encode())
            app.update(data)
    manifest = dict(app_sha=app.hexdigest(), sources={p: sha256(b).hexdigest() for p, b in files.items()})
    (archive / "sha256.json").write_text(json.dumps(manifest), encoding="utf8")
    (root / "replay.py").write_bytes(b"pass")
    lock = dict(archive_sha=sha256((archive / "app-sources.zip").read_bytes()).hexdigest(),
                manifest_sha=sha256((archive / "sha256.json").read_bytes()).hexdigest(),
                dependencies=["app/selector.py"], scripts={"replay.py": sha256(b"pass").hexdigest()})
    (archive / "replay.json").write_text(json.dumps(lock), encoding="utf8")
    return root, archive, sha256((archive / "replay.json").read_bytes()).hexdigest(), app.hexdigest()


def test_frozen_source_is_data_and_allows_unrelated_changes(frozen_replay):
    root, archive, lock, app_sha = frozen_replay
    (root / "app/engine.py").write_bytes(b"unrelated change")
    (root / "app/new.py").write_bytes(b"new")
    verify_replay(root, archive, lock, app_sha)
    with pytest.raises(ValueError, match="总指纹"):
        verify_replay(root, archive, lock, "0" * 64)


@pytest.mark.parametrize("name", ["app/selector.py", "replay.py", "sha256.json", "replay.json", "app-sources.zip"])
def test_replay_rejects_missing_or_changed_files(frozen_replay, name):
    root, archive, lock, app_sha = frozen_replay
    path = (root if name.endswith(".py") else archive) / name
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="指纹"):
        verify_replay(root, archive, lock, app_sha)
    path.unlink()
    with pytest.raises(ValueError, match="缺失"):
        verify_replay(root, archive, lock, app_sha)


def test_resigned_container_does_not_replace_original_application(frozen_replay):
    root, archive, _, app_sha = frozen_replay
    bundle, config = archive / "app-sources.zip", archive / "replay.json"
    with ZipFile(bundle, "w") as src:
        src.writestr("app/selector.py", (root / "app/selector.py").read_bytes())
        src.writestr("app/engine.py", b"changed")
    lock = json.loads(config.read_bytes())
    lock["archive_sha"] = sha256(bundle.read_bytes()).hexdigest()
    config.write_text(json.dumps(lock), encoding="utf8")
    with pytest.raises(ValueError, match="归档源码"):
        verify_replay(root, archive, sha256(config.read_bytes()).hexdigest(), app_sha)
