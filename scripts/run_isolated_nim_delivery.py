"""Reproduce the registered protocol in a subprocess using the pinned application ZIP."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import sys
from unittest.mock import patch
from zipfile import ZipFile

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import run_nim_delivery as pair
from scripts.run_fair_pairs import ROOT, digest, require

WORK = ROOT / "tests/_tmp/nim-delivery-isolated-20270101"
SNAPSHOT = WORK / "application.zip"
LOCK = "bdce8a1ca689c578cff02167dbec16e82f404d22f2b63e9b4e2efe6207c839f6"
RECOVERY = ROOT / "docs/preregister/2027-01-01-Super交付隔离重启.md"
registered_settings = pair.settings


def source_sha():
    require(digest(SNAPSHOT) == LOCK, "frozen source archive drift")
    code = sha256()
    with ZipFile(SNAPSHOT) as archive:
        for name in sorted(archive.namelist(), key=Path):
            require(name.startswith("app/") and name.endswith(".py") and ".." not in name, "invalid archive")
            code.update(name.encode())
            code.update(archive.read(name))
        require(sha256(archive.read("app/judge.py")).hexdigest() == digest(ROOT / "app/judge.py"), "judge drift")
    return code.hexdigest()


def settings(cfg):
    meta = registered_settings(cfg)
    # base.settings hashes the editable app directory. The import source here is the archived tree.
    meta.update(app_sha=source_sha(), snapshot_sha=LOCK, recovery_sha=digest(RECOVERY),
                isolated_runner_sha=digest(Path(__file__)))
    return meta


def main():
    try:
        source_sha()
        require("app" not in sys.modules, "a fresh process is required")
        sys.path.insert(0, str(SNAPSHOT))
        from app import config
        from app.loop import engine

        for module in (config, engine):
            require(Path(module.__file__).is_relative_to(SNAPSHOT), "unexpected application source")
        with (patch.object(config, "ROOT", ROOT), patch.object(config, "DEFAULT_CONFIG", ROOT / "config.yaml"),
              patch.object(pair, "WORK", WORK), patch.object(pair, "settings", settings)):
            pair.main()
    except BaseException:
        if "--run" in sys.argv[1:]:
            (WORK / "pause").touch()
        raise


if __name__ == "__main__":
    main()
