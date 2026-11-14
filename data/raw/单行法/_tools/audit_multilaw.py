"""扩语料自检：逐部打印条数 / 首末条 / 缺号 / 重号 / 空条 / 编章节 / 字数。

用法（本机中文 stdout 需要 UTF-8）：
    set PYTHONIOENCODING=utf-8 && set PYTHONUTF8=1
    D:/ProgramData/anaconda3/envs/civil-qa/python.exe data/raw/单行法/_tools/audit_multilaw.py

判据只有一条：**首条=1、末条=应有条数、缺号 0、重号 0、无空条、章结构完整**。
扩语料这条线唯一的致命错误是编造条文，而缺条与重号是它最直接的形态，所以每部法
都必须逐条过一遍，不能只看总数对得上。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))

from app.corpus.parser import STATUTE_SOURCES, parse_file, validate  # noqa: E402

BASE = ROOT / "data" / "raw" / "单行法"

# 加做 4 部：原文已入库，但**未登记**进 STATUTE_SOURCES（是否随本次一并 ingest，由 Lead 决定），
# 因此在这里单独列出并标注来源，避免把「已备语料」误读成「已入库」。
EXTRA = (
    ("合伙企业法", "中华人民共和国合伙企业法", "2007-06-01", 109),
    ("保险法", "中华人民共和国保险法", "2015-04-24", 185),
    ("著作权法", "中华人民共和国著作权法", "2021-06-01", 67),
    ("企业破产法", "中华人民共和国企业破产法", "2007-06-01", 136),
)

ROWS = [(s.law_abbr, s.law, s.effective_date, s.expected_total, "必做") for s in STATUTE_SOURCES]
ROWS += [(abbr, law, eff, expect, "加做未登记") for abbr, law, eff, expect in EXTRA]


def audit(abbr: str, law: str, eff: str, expect: int) -> dict | None:
    p = BASE / abbr / (abbr + ".md")
    if not p.exists():
        return None
    arts = parse_file(p, law, abbr, eff)
    st = validate(arts, expect)
    parts: list[str] = []
    chapters: list[str] = []
    sections: list[str] = []
    for a in arts:
        if a.part and a.part not in parts:
            parts.append(a.part)
        if a.chapter and a.chapter not in chapters:
            chapters.append(a.chapter)
        if a.section and a.section not in sections:
            sections.append(a.section)
    return {
        "n": st.total,
        "expect": expect,
        "first": st.first_no,
        "last": st.last_no,
        "missing": st.missing,
        "dup": sorted(set(st.duplicated)),
        "empty": sum(1 for a in arts if not a.text.strip()),
        "parts": len(parts),
        "chapters": len(chapters),
        "sections": len(sections),
        "chars": sum(len(a.text) for a in arts),
    }


def main() -> int:
    fmt = "%-16s %5s %5s %5s %6s %7s %4s %4s %4s %7s  %s"
    print(fmt % ("法", "条数", "期望", "首条", "末条", "缺/重", "编", "章", "节", "字数", "类别"))
    print("-" * 98)
    bad: list[str] = []
    total = 0
    chars = 0
    for abbr, law, eff, expect, tag in ROWS:
        r = audit(abbr, law, eff, expect)
        if r is None:
            print("%-16s  缺少 Markdown 语料" % abbr)
            bad.append(abbr)
            continue
        ok = (
            r["n"] == r["expect"]
            and not r["missing"]
            and not r["dup"]
            and not r["empty"]
            and r["chapters"] > 0
        )
        if not ok:
            bad.append(abbr)
        total += r["n"]
        chars += r["chars"]
        print(
            fmt
            % (
                abbr,
                r["n"],
                r["expect"],
                r["first"],
                r["last"],
                "%d/%d" % (len(r["missing"]), len(r["dup"])),
                r["parts"],
                r["chapters"],
                r["sections"],
                r["chars"],
                tag + ("" if ok else "  <!>"),
            )
        )
        if r["missing"]:
            print("     缺号: %s" % r["missing"][:10])
        if r["dup"]:
            print("     重号: %s" % r["dup"][:10])
        if r["empty"]:
            print("     空条文: %d 条" % r["empty"])
        if not r["chapters"]:
            print("     未识别出任何章标题")
    print("-" * 98)
    print("合计 %d 部 / %d 条 / %d 字" % (len(ROWS) - len(bad), total, chars))
    print("不合格: %s" % (bad if bad else "无"))
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
