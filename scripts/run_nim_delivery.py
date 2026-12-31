"""Frozen two-condition follow-up on existing development questions. Only --run is live."""
from __future__ import annotations

from contextlib import ExitStack
import json
from pathlib import Path
import sys
from unittest.mock import patch

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import run_issue_ablation as runner
from scripts.run_fair_pairs import ROOT, digest, require

WORK = ROOT / "tests/_tmp/nim-delivery-20270101"
REGISTRATION = ROOT / "docs/preregister/2027-01-01-Super交付配对.md"
IDS = runner.IDS.copy()
MODES = ("baseline", "revised")
ORDERS = (MODES, MODES[::-1], MODES, MODES[::-1])
_base_settings = runner.settings
_base_response = runner.after_response
_base_request = runner.before_request


def route(mode):
    require(mode in MODES, "unknown mode")
    active = str(int(mode == "revised"))
    return dict(runner.pilot.route("baseline"), CIVIL_QA_ISSUE_GUIDE="0", CIVIL_QA_ISSUE_CHECK=active,
                CIVIL_QA_ISSUE_PARAGRAPH=active, CIVIL_QA_ISSUE_MIXED=active)


def plan(worker):
    require(worker in range(1, 5), "invalid worker")
    for pos in range(worker, len(IDS) + 1, 4):
        for arm in ORDERS[worker-1]:
            yield pos, IDS[pos-1], arm


def settings(cfg):
    # Reuse the registered four-arm preflight, including the prior baseline resource fingerprints.
    meta = _base_settings(cfg)
    require(meta["model"] == "nvidia/nemotron-3.5-super-vl-120b-a12b" and meta["ids"] == IDS, "model or data drift")
    meta.update(base_runner_sha=digest(Path(runner.__file__)), runner_sha=digest(Path(__file__)),
                registration_sha=digest(REGISTRATION), orders=[list(o) for o in ORDERS],
                arms={arm: route(arm) for arm in MODES})
    return meta


def before(request):
    _base_request(request)
    if json.loads(request.content).get("model") != runner.base.MODEL:
        (WORK / "pause").touch()
        raise RuntimeError("model changed")


def after(worker, response):
    if response.status_code == 402:
        (WORK / "pause").touch()
    _base_response(worker, response)


def main():
    overrides = dict(WORK=WORK, REGISTRATION=REGISTRATION, ORDERS=ORDERS, MODES=MODES,
                     route=route, plan=plan, settings=settings, before_request=before, after_response=after)
    with ExitStack() as stack:
        for name, value in overrides.items():
            stack.enter_context(patch.object(runner, name, value))
        runner.main()


if __name__ == "__main__":
    main()
