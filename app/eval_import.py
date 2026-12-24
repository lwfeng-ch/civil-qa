"""Strict, stateless preview and confirmation of evaluation sets."""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import re
import secrets
import time
import zipfile
from pathlib import Path

import openpyxl

from .eval_store import Problem, version
from .judge import is_article_id
from .security.pii import mask

HEADER = (
    "题号",
    "类别",
    "难度",
    "所属编章",
    "案例/素材",
    "问题",
    "标准回答",
    "权威依据",
    "必含要点",
    "禁止出现（一票否决）",
    "标准条号",
    "来源级别",
)
CATEGORIES = {
    "单条适用": "single",
    "跨条综合": "cross",
    "多轮追问": "multi",
    "超范围拒答": "refuse",
    "对抗纠错": "adversarial",
}
MAX_BYTES = 5 * 1024**2
MAX_ITEMS = 500
MAX_EXPANDED = 32 * 1024**2
MAX_MEMBERS = 256
PREVIEW_TTL = 600
_SIGNING_KEY = secrets.token_bytes(32)


def template() -> bytes:
    return (",".join(HEADER) + "\r\n").encode("utf-8-sig")


def _error(row, column, reason):
    return dict(row=row, column=column, reason=reason)


def reject(reason, status=400):
    raise Problem(status, "invalid_file", reason, errors=[_error(0, "文件", reason)])


def _sheet(data):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        files = archive.infolist()
        if len(files) > MAX_MEMBERS or sum(f.file_size for f in files) > MAX_EXPANDED:
            reject("工作簿解压后过大", 413)
        for f in files:
            name = f.filename.lower()
            if f.flag_bits & 1 or "vbaproject" in name or "externallinks/" in name:
                reject("请移除加密、宏和外部链接")
            if name.endswith((".xml", ".rels")):
                text = archive.read(f).replace(b"\x00", b"").lower()
                if b"<!doctype" in text or b"<!entity" in text or b'targetmode="external"' in text:
                    reject("工作簿含外部引用或非标准 XML")
    book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, keep_links=False)
    try:
        if len(book.worksheets) != 1:
            reject("工作簿须只有一张数据表")
        sheet = book.worksheets[0]
        sheet.reset_dimensions()
        for n, cells in enumerate(sheet.iter_rows(), 1):
            if n > MAX_ITEMS * 4 + 1:
                reject("工作表行数过多，请清理多余的空行", 413)
            for i, cell in enumerate(cells):
                if cell.data_type in ("e", "f"):
                    raise Problem(
                        400,
                        "invalid_cell",
                        "请将错误或公式粘贴为值",
                        errors=[_error(n, str(i + 1), "不支持公式或错误值")],
                    )
            values = [cell.value for cell in cells]
            if len(values) < len(HEADER):
                values += [None] * (len(HEADER) - len(values))
            yield values
    finally:
        book.close()


def _parts(text):
    return [re.sub(r"^\s*\d+(?:[.．](?!\d)|、)\s*", "", line).strip() for line in text.splitlines() if line.strip()]


def _normalize(rows):
    columns = [str(c or "").strip() for c in next(rows, [])]
    columns = ["案例/素材" if c == "案例素材" else c for c in columns]
    if sorted(columns) != sorted(HEADER):
        errors = [
            _error(1, c, "缺列" if c not in columns else "列名重复或未知")
            for c in dict.fromkeys([*HEADER, *columns])
            if columns.count(c) != 1 or c not in HEADER
        ]
        raise Problem(400, "columns", "请按模板补齐列名", errors=errors)
    errors, items, ids = [], [], set()
    for n, raw in enumerate(rows, 2):
        if not any(v is not None and str(v).strip() for v in raw):
            continue
        if len(items) >= MAX_ITEMS:
            reject("每份最多 500 题", 413)
        if len(raw) != len(columns):
            errors.append(_error(n, "整行", "列数与表头不符"))
            continue
        fields = {key: mask(str(value if value is not None else "").strip())[0] for key, value in zip(columns, raw)}
        qid, category, level, part, case, q, standard, authority, kp, mn, gold, tier = (fields[key] for key in HEADER)
        for column in ("题号", "类别", "难度", "问题", "标准回答", "必含要点"):
            if not fields[column]:
                errors.append(_error(n, column, "必填项为空"))
        if qid in ids:
            errors.append(_error(n, "题号", "同一文件中题号重复"))
        ids.add(qid)
        cat = CATEGORIES.get(category)
        if not cat:
            errors.append(_error(n, "类别", "请使用模板中的五种类别"))
        refs = [v.strip() for v in gold.split("、")] if gold else []
        if (cat != "refuse" and not refs) or any(not is_article_id(ref) or re.search(r"#第0+条$", ref) for ref in refs):
            errors.append(_error(n, "标准条号", "请用《法律名》#第数字条，以顿号分隔"))
        turns = []
        if cat == "multi":
            for i, turn in enumerate(q.split("｜"), 1):
                matched = re.fullmatch(rf"\s*第{i}轮[：:]\s*(.+)", turn.strip(), re.S)
                if not matched or not matched[1].strip():
                    errors.append(_error(n, "问题", "请用第1轮：… ｜ 第2轮：… 连续编号"))
                    break
                turns.append(matched[1].strip())
            if len(turns) < 2:
                errors.append(_error(n, "问题", "多轮追问至少需要两轮"))
        elif re.match(r"第\d+轮[：:]", q):
            errors.append(_error(n, "问题", "分轮问题须选择多轮追问"))
        answers, points, forbidden = _parts(standard), _parts(kp), _parts(mn)
        for column, entries in (("标准回答", answers), ("必含要点", points), ("禁止出现（一票否决）", forbidden)):
            if fields[column] and (not entries or not all(entries)):
                errors.append(_error(n, column, "编号后须有条目内容"))
        item = dict(
            id=qid,
            category=cat,
            level=level,
            part=part,
            case_ref=case,
            question=turns[0] if turns else q,
            standard_answer=answers,
            conclusion=answers[0] if answers else "",
            authority=authority.splitlines(),
            key_points=points,
            must_not=forbidden,
            gold_articles=list(dict.fromkeys(refs)),
            source_tier=tier,
            answerable=cat != "refuse",
        )
        if turns:
            item["turns"] = turns
        items.append(item)
    if errors:
        raise Problem(400, "invalid_rows", "请修改后重新预览，整份文件尚未导入", errors=errors)
    if not items:
        reject("测试集没有题目")
    return items


def parse(filename, data):
    if len(data) > MAX_BYTES:
        reject("文件不能超过 5 MB", 413)
    suffix = Path(filename).suffix.lower()
    if suffix not in (".csv", ".xlsx"):
        reject("请将旧 .xls 另存为 .xlsx 或 UTF-8 CSV", 415)
    try:
        rows = (
            _sheet(data)
            if suffix == ".xlsx"
            else csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
        )
        return _normalize(rows)
    except Problem:
        raise
    except Exception:
        reject("文件损坏或编码错误，请按模板重新另存")


def _token(uid, filename, data, digest, expiry):
    payload = f"{uid}:{expiry}:{digest}:{hashlib.sha256(data).hexdigest()}:{filename}".encode()
    return f"{expiry}." + hmac.digest(_SIGNING_KEY, payload, "sha256").hex()


def safe_name(name):
    return mask(re.split(r"[/\\]", name)[-1][:150])[0]


def preview(uid, filename, data):
    items = parse(filename, data)
    digest = version(items)
    return dict(
        filename=safe_name(filename),
        count=len(items),
        version=digest,
        preview=items[:5],
        preview_token=_token(uid, filename, data, digest, int(time.time()) + PREVIEW_TTL),
    )


def confirm(uid, filename, data, token):
    items = parse(filename, data)
    expiry = token.partition(".")[0]
    if (
        not re.fullmatch(r"\d{10}", expiry)
        or int(expiry) <= time.time()
        or not token.isascii()
        or not hmac.compare_digest(_token(uid, filename, data, version(items), expiry), token)
    ):
        raise Problem(409, "preview_changed", "文件或预览凭据已变化，请重新预览")
    return items
