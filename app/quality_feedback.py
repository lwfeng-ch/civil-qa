"""Create reviewed, private regression sets and look up their latest evaluation."""
from __future__ import annotations

import csv
from hashlib import sha256
import io
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from . import eval_import
from .eval_store import Problem, conflict, version
from .security.pii import mask


class Regression(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1, strict=True)
    confirmed: StrictBool
    question: str = Field(min_length=1, max_length=6000)
    category: Literal["single", "cross", "adversarial", "multi", "refuse"] = "single"
    standard_answer: str = Field(min_length=1, max_length=5000)
    key_points: str = Field(min_length=1, max_length=3000)
    gold_articles: list[str] = Field(default_factory=list, max_length=24)


def normalize(fid, body, article_conn):
    if not body.confirmed:
        raise Problem(400, "confirm", "请确认问题已脱敏且可用于开发回归")
    if not body.question.strip() or not body.standard_answer.strip() or not body.key_points.strip():
        raise Problem(400, "empty", "问题、标准回答和必含要点都需要填写")
    if any(mask(text)[1] for text in (body.question, body.standard_answer, body.key_points)):
        raise Problem(400, "pii", "内容含疑似个人识别信息，请脱敏后重新确认")
    category = next(name for name, code in eval_import.CATEGORIES.items() if code == body.category)
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(eval_import.HEADER)
    writer.writerow([
        f"FB{fid}R{body.revision}", category, "开发回归", "", "", body.question, body.standard_answer,
        "", body.key_points, "", "、".join(body.gold_articles), "人工整理",
    ])
    # Use the same normalization as the workbench, including its multi-turn and refusal rules.
    items = eval_import.parse("feedback.csv", stream.getvalue().encode("utf-8"))
    for aid in items[0]["gold_articles"]:
        if not article_conn.execute("SELECT 1 FROM articles WHERE id=?", (aid,)).fetchone():
            raise Problem(400, "missing_article", "标准条号在当前法条库中不存在，请核对法名与条号")
    return items


def build_regression(chats, evaluations, uid, fid, revision, items):
    """Serialize against edits and recover a set committed before its chat-side link."""
    digest = version(items)
    with chats._conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute(
            """SELECT f.status,f.revision,f.session_id FROM feedback f
               JOIN messages m ON m.id=f.message_id AND m.session_id=f.session_id AND m.role='assistant'
               JOIN sessions s ON s.id=f.session_id WHERE f.id=?""", (fid,),
        ).fetchone()
        if current is None:
            raise Problem(404, "not_found", "反馈不存在")
        if current["revision"] != revision or current["status"] != "accepted":
            raise conflict("反馈已更新或未采纳，请重新载入后核对")
        params = (fid, revision, uid)
        link = conn.execute(
            "SELECT set_id FROM feedback_sets WHERE feedback_id=? AND revision=? AND creator_id=?", params,
        ).fetchone()
        # Include a session-derived suffix so the same local feedback number in a fresh
        # demo database cannot accidentally reattach an earlier evaluation.
        suffix = sha256(current["session_id"].encode()).hexdigest()[:12]
        filename = f"反馈回归-{fid}-v{revision}-{suffix}.csv"
        with evaluations.db() as db:
            if link:
                existing = db.execute(
                    "SELECT id,name,version,removed_at FROM eval_sets WHERE creator_id=? AND id=?",
                    (uid, link["set_id"]),
                ).fetchone()
                if not existing or existing["removed_at"] is not None:
                    raise conflict("原题集已移除，请查看已有批次")
            else:
                existing = db.execute(
                    """SELECT id,name,version,removed_at FROM eval_sets
                       WHERE creator_id=? AND filename=? AND removed_at IS NULL ORDER BY created_at DESC LIMIT 1""",
                    (uid, filename),
                ).fetchone()
        if existing and existing["version"] != digest:
            raise conflict("此反馈版本已有不同的回归标注，请查看已创建的题集")
        created = existing is None
        meta = evaluations.create_set(uid, filename, items) if created else existing
        if not link:
            conn.execute(
                "INSERT INTO feedback_sets(feedback_id,revision,creator_id,set_id,version) VALUES(?,?,?,?,?)",
                (*params, meta["id"], digest),
            )
        return dict(created=created, set_id=meta["id"], name=meta["name"], version=digest)


def attach_results(evaluations, uid, rows):
    """Only the submitter of a private set can see its runs, including completed mock runs."""
    links = {r["regression"]["set_id"]: r["regression"] for r in rows if r["regression"]}
    if not links:
        return
    placeholders = ",".join("?" for _ in links)
    with evaluations.db() as db:
        for item in db.execute(
            f"""SELECT s.id,s.version,s.name,s.removed_at,r.id AS run_id,r.status AS run_status,
                       r.mode,r.driver,e.row_json
                FROM eval_sets s LEFT JOIN eval_runs r ON r.id=(
                    SELECT rr.id FROM eval_runs rr WHERE rr.creator_id=s.creator_id AND rr.set_id=s.id
                      AND rr.version=s.version ORDER BY rr.started_at DESC,rr.rowid DESC LIMIT 1)
                LEFT JOIN eval_rows e ON e.run_id=r.id AND e.position=1
                WHERE s.creator_id=? AND s.id IN ({placeholders})""", (uid, *links),
        ):
            link = links[item["id"]]
            if item["version"] != link["version"]:
                raise conflict("回归题集版本不一致，请检查评测库")
            result = json.loads(item["row_json"]) if item["row_json"] else {}
            link.update(name=item["name"], removed=item["removed_at"] is not None, run_id=item["run_id"],
                        run_status=item["run_status"], driver=item["driver"], mode=item["mode"],
                        ok=result.get("ok"), answer_status=result.get("status"),
                        precision=result.get("precision"), recall=result.get("recall"))
    for link in links.values():
        if "name" not in link:
            link.update(name="题集不可用", removed=True, run_id=None, run_status=None)
