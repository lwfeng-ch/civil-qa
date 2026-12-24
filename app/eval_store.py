"""Private snapshots, checkpoints and published evaluation artifacts."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile
import time
from contextlib import closing, contextmanager, suppress
from pathlib import Path
from uuid import uuid4

from .db.migrate import migrate
from .eval import ROOT, load_questions
from .eval_health import compare_health

ACTIVE = ("running", "stopping")
RESUMABLE = ("stopped", "interrupted")
BUILTIN = "builtin"
MIGRATIONS = [
    (
        1,
        """
CREATE TABLE eval_sets (
 id TEXT NOT NULL PRIMARY KEY, creator_id INTEGER NOT NULL, name TEXT NOT NULL, filename TEXT NOT NULL,
 version TEXT NOT NULL, items_json TEXT NOT NULL, count INTEGER NOT NULL CHECK(count BETWEEN 1 AND 500),
 created_at REAL NOT NULL, removed_at REAL);
CREATE INDEX owned_sets ON eval_sets(creator_id,removed_at,created_at);
CREATE TABLE eval_runs (
 id TEXT NOT NULL PRIMARY KEY, creator_id INTEGER NOT NULL, request_id TEXT NOT NULL,
 set_id TEXT NOT NULL, set_name TEXT NOT NULL, version TEXT NOT NULL, items_json TEXT NOT NULL,
 mode TEXT NOT NULL, driver TEXT NOT NULL, model TEXT NOT NULL, profile_hash TEXT NOT NULL,
 must_not_kind TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'running'
 CHECK(status IN ('running','stopping','stopped','interrupted','completed')),
 attempt INTEGER NOT NULL DEFAULT 1, total INTEGER NOT NULL, done INTEGER NOT NULL DEFAULT 0 CHECK(done BETWEEN 0 AND total),
 current_position INTEGER, started_at REAL NOT NULL, updated_at REAL NOT NULL, finished_at REAL,
 elapsed_s REAL NOT NULL DEFAULT 0, summary_json TEXT NOT NULL, error_code TEXT, report_md TEXT, analysis_json TEXT,
 UNIQUE(creator_id,request_id));
CREATE UNIQUE INDEX single_eval ON eval_runs((1)) WHERE status IN ('running','stopping');
CREATE INDEX owned_runs ON eval_runs(creator_id,started_at,id);
CREATE INDEX comparable ON eval_runs(creator_id,version,mode,driver,status,finished_at);
CREATE TABLE eval_rows (
 run_id TEXT NOT NULL REFERENCES eval_runs(id), position INTEGER NOT NULL, question_id TEXT NOT NULL,
 row_json TEXT NOT NULL, judge_json TEXT NOT NULL, turns_json TEXT NOT NULL,
 PRIMARY KEY(run_id,position), UNIQUE(run_id,question_id));
""",
    )
]


class Problem(Exception):
    """Only these safe messages are returned by workbench endpoints."""

    def __init__(self, status, code, message, **data):
        self.status = status
        self.detail = dict(code=code, message=message, **data)
        super().__init__(message)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def version(items):
    return hashlib.sha256(encode(items).encode()).hexdigest()


def required(row):
    if row is None:
        raise Problem(404, "not_found", "资源不存在")
    return dict(row)


def conflict(message="批次状态已更新，请刷新", code="conflict"):
    return Problem(409, code, message)


def run_view(run):
    keys = (
        "id",
        "set_id",
        "set_name",
        "version",
        "mode",
        "driver",
        "model",
        "status",
        "attempt",
        "total",
        "done",
        "started_at",
        "finished_at",
        "elapsed_s",
        "error_code",
    )
    view = {k: run[k] for k in keys}
    summary = json.loads(run["summary_json"])
    pos = run["current_position"]
    current = None
    if pos:
        item = json.loads(run["items_json"])[pos - 1]
        current = dict(position=pos, id=item["id"], question=item["question"][:160])
    view.update(
        current=current,
        report_ready=run["report_md"] is not None,
        completion_rate=summary.get("completion_rate"),
        completion_rate_denominator=run["done"],
        overall_ok_rate=summary.get("overall_ok_rate"),
        n_ok_rate_denominator=summary.get("n_ok_rate_denominator", 0),
    )
    return view


def _check_dir(path):
    path = Path(path).absolute()
    for part in reversed([path, *path.parents]):
        if part.is_symlink() or (
            part.exists() and getattr(part.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise Problem(503, "unsafe_path", "私有目录不可用")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)


def _publish(path, content):
    _check_dir(path.parent)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise Problem(503, "unsafe_path", "私有文件不可用")
    fd, tmp = tempfile.mkstemp(prefix=".eval-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content.encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(tmp)


def _lease(file):
    if os.name == "nt":
        import msvcrt

        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


class Store:
    def __init__(self, path=None):
        self.path = Path(path or os.getenv("CIVIL_QA_EVAL_DB") or ROOT / "data/eval.db").absolute()
        default = self.path == ROOT / "data/eval.db"
        self.set_root = self.path.parent / "eval/sets"
        self.report_root = (ROOT if default else self.path.parent) / "reports/eval"
        _check_dir(self.path.parent)
        self.lock = open(str(self.path) + ".lock", "a+b")
        try:
            _lease(self.lock)
        except OSError:
            self.close()
            raise Problem(503, "locked", "评测库已被占用") from None
        try:
            with self.db() as c:
                c.execute("PRAGMA journal_mode=WAL")
                migrate(c, "eval", MIGRATIONS, backup_dir=self.path.parent / "backups")
                c.execute(
                    "UPDATE eval_runs SET status='interrupted',current_position=NULL,error_code='restarted' WHERE status IN ('running','stopping')"
                )
            self.reconcile()
        except BaseException:
            self.close()
            raise

    def close(self):
        self.lock.close()

    @contextmanager
    def db(self, write=False):
        with closing(sqlite3.connect(self.path, timeout=5, isolation_level=None)) as c:
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA foreign_keys=ON")
            if write:
                c.execute("BEGIN IMMEDIATE")
            with c:
                yield c

    def reconcile(self):
        """An orphan cannot be served. Quarantine only files in our private UUID layout."""
        with self.db() as c:
            sets = list(c.execute("SELECT creator_id,id,items_json FROM eval_sets WHERE removed_at IS NULL"))
            published = {self.set_path(r["creator_id"], r["id"]) for r in sets}
            for r in c.execute("SELECT creator_id,id,analysis_json FROM eval_runs WHERE report_md IS NOT NULL"):
                published.add(self.report_path(r["creator_id"], r["id"]))
                if r["analysis_json"]:
                    published.add(
                        self.report_path(r["creator_id"], r["id"], json.loads(r["analysis_json"])["revision"])
                    )
        for root, pattern in ((self.set_root, "*/*"), (self.report_root, "*/*/*")):
            if not root.exists():
                continue
            _check_dir(root)
            for file in root.glob(pattern):
                rel = file.relative_to(root).parts
                if (
                    file in published
                    or not rel[0].isdigit()
                    or not re.fullmatch(
                        r"(?:[0-9a-f-]{36}\.jsonl|base\.md|full-[0-9a-f-]{36}\.md|\.eval-.+)", file.name
                    )
                ):
                    continue
                _check_dir(file.parent)
                if file.is_file() and not file.is_symlink():
                    with suppress(OSError):
                        file.rename(file.with_name(".orphan-" + str(uuid4())))
        for r in sets:
            path = self.set_path(r["creator_id"], r["id"])
            with suppress(OSError, Problem):
                self.repair(path, self.jsonl(json.loads(r["items_json"])))

    @staticmethod
    def repair(path, text):
        _check_dir(path.parent)
        if path.is_symlink():
            raise Problem(503, "unsafe_path", "私有文件不可用")
        if not path.is_file() or path.stat().st_size != len(text.encode()) or path.read_bytes() != text.encode():
            _publish(path, text)

    @staticmethod
    def jsonl(items):
        return "".join(encode(item) + "\n" for item in items)

    def set_path(self, uid, sid):
        return self.set_root / str(int(uid)) / (sid + ".jsonl")

    def report_path(self, uid, rid, revision=None):
        if not re.fullmatch("[0-9a-f-]{36}", rid) or (revision and not re.fullmatch("[0-9a-f-]{36}", revision)):
            raise Problem(503, "invalid_id", "报告标识无效")
        return self.report_root / str(int(uid)) / rid / (f"full-{revision}.md" if revision else "base.md")

    def create_set(self, uid, filename, items):
        sid = str(uuid4())
        meta = dict(
            id=sid,
            name=Path(filename).stem,
            filename=filename,
            count=len(items),
            version=version(items),
            created_at=time.time(),
        )
        file = self.set_path(uid, sid)
        _publish(file, self.jsonl(items))
        try:
            with self.db(True) as c:
                c.execute(
                    """INSERT INTO eval_sets(id,creator_id,name,filename,count,version,created_at,items_json)
                VALUES(:id,:creator_id,:name,:filename,:count,:version,:created_at,:items_json)""",
                    dict(meta, creator_id=uid, items_json=encode(items)),
                )
        except Exception:
            with self.db() as c:
                if not c.execute("SELECT 1 FROM eval_sets WHERE id=?", (sid,)).fetchone():
                    file.unlink(missing_ok=True)
            raise
        return dict(meta, source="import")

    def dataset(self, c, uid, sid):
        if sid == BUILTIN:
            items = load_questions()
            return dict(
                id=sid,
                name="内置测试集",
                filename="questions.jsonl",
                source=BUILTIN,
                count=len(items),
                version=version(items),
                created_at=None,
            ), items
        meta = required(
            c.execute(
                """SELECT id,name,filename,count,version,created_at,items_json FROM eval_sets
            WHERE creator_id=? AND id=? AND removed_at IS NULL""",
                (uid, sid),
            ).fetchone()
        )
        return dict(source="import", **{k: v for k, v in meta.items() if k != "items_json"}), json.loads(
            meta["items_json"]
        )

    def sets(self, uid):
        with self.db() as c:
            return [
                self.dataset(c, uid, BUILTIN)[0],
                *[
                    dict(r, source="import")
                    for r in c.execute(
                        """SELECT id,name,filename,count,version,created_at
                    FROM eval_sets WHERE creator_id=? AND removed_at IS NULL ORDER BY created_at DESC""",
                        (uid,),
                    )
                ],
            ]

    def remove(self, uid, sid):
        if sid == BUILTIN:
            raise conflict("内置测试集不能移除", "protected")
        with self.db(True) as c:
            self.dataset(c, uid, sid)
            if c.execute(
                "SELECT 1 FROM eval_runs WHERE creator_id=? AND set_id=? AND status IN ('running','stopping')",
                (uid, sid),
            ).fetchone():
                raise conflict("该测试集仍有批次正在运行", "in_use")
            c.execute("UPDATE eval_sets SET removed_at=? WHERE id=? AND creator_id=?", (time.time(), sid, uid))

    @staticmethod
    def owned(c, uid, rid):
        return required(c.execute("SELECT * FROM eval_runs WHERE creator_id=? AND id=?", (uid, rid)).fetchone())

    def run(self, uid, rid):
        with self.db() as c:
            return self.owned(c, uid, rid)

    @staticmethod
    def records(c, rid, through=None):
        rows = c.execute(
            "SELECT row_json,judge_json FROM eval_rows WHERE run_id=? AND position<=? ORDER BY position",
            (rid, through or 500),
        )
        return [(json.loads(r[0]), json.loads(r[1])) for r in rows]

    def snapshot(self, uid, rid, after=0):
        with self.db() as c:
            c.execute("BEGIN")
            r = self.owned(c, uid, rid)
            if after < 0 or after > r["done"]:
                raise Problem(400, "cursor", "无效的题序")
            rows = []
            for row in c.execute(
                "SELECT row_json FROM eval_rows WHERE run_id=? AND position>? ORDER BY position", (rid, after)
            ):
                item = json.loads(row[0])
                rows.append(
                    {
                        k: item.get(k)
                        for k in (
                            "id",
                            "position",
                            "question",
                            "category",
                            "level",
                            "multi",
                            "status",
                            "ok",
                            "review_required",
                            "execution_failure",
                            "failure_types",
                            "precision",
                            "recall",
                            "key_point_rate",
                            "rounds",
                            "tokens",
                            "elapsed",
                            "retrieval_health",
                            "stripped_count",
                        )
                        if k in item or k not in ("retrieval_health", "stripped_count")
                    }
                )
            trend = []
            current = json.loads(r["summary_json"])
            for item in c.execute(
                """SELECT id,model,finished_at,summary_json,profile_hash,status,done,total FROM eval_runs
                   WHERE creator_id=? AND version=? AND mode=? AND driver=? AND status='completed' ORDER BY finished_at""",
                (uid, r["version"], r["mode"], r["driver"]),
            ):
                summary = json.loads(item["summary_json"])
                comparable, note = compare_health(r, current, item, summary)
                trend.append(
                    dict(
                        id=item["id"],
                        model=item["model"],
                        finished_at=item["finished_at"],
                        overall_ok_rate=summary.get("overall_ok_rate"),
                        n_ok_rate_denominator=summary.get("n_ok_rate_denominator", 0),
                        comparable=comparable,
                        comparison_note=note,
                    )
                )
            return dict(run=run_view(r), summary=current, rows=rows, trend=trend)

    def publish_report(self, uid, rid, markdown, analysis=None):
        from .eval_report import with_analysis

        rev = analysis["revision"] if analysis else None
        file = self.report_path(uid, rid, rev)
        published = False
        try:
            with self.db(True) as c:
                r = self.owned(c, uid, rid)
                if analysis:
                    if r["status"] != "completed":
                        raise conflict()
                    c.execute("UPDATE eval_runs SET analysis_json=? WHERE id=?", (encode(analysis), rid))
                else:
                    if r["done"] != r["total"] or r["status"] not in ACTIVE:
                        raise conflict()
                    c.execute(
                        "UPDATE eval_runs SET status='completed',report_md=?,finished_at=?,current_position=NULL,error_code=NULL WHERE id=?",
                        (markdown, time.time(), rid),
                    )
                _publish(file, with_analysis(markdown, analysis))
                published = True
        except Exception:
            if published:
                # A failed COMMIT acknowledgement can still mean the revision is live.
                with self.db(True) as c:
                    current = self.owned(c, uid, rid)
                    if rev:
                        if json.loads(current["analysis_json"] or "{}").get("revision") == rev:
                            return
                    elif current["report_md"] is not None:
                        return
                    _check_dir(file.parent)
                    file.unlink(missing_ok=True)
            raise

    def report(self, uid, rid, variant):
        from .eval_report import with_analysis

        r = self.run(uid, rid)
        if not r["report_md"]:
            raise conflict("报告尚未就绪", "not_ready")
        analysis = json.loads(r["analysis_json"]) if variant == "full" and r["analysis_json"] else None
        text = with_analysis(r["report_md"], analysis)
        with suppress(OSError, Problem):
            self.repair(self.report_path(uid, rid, analysis["revision"] if analysis else None), text)
        return dict(markdown=text, analysis=analysis)
