"""把本机官方 docx 转成与民法典同格式的 Markdown（一次性数据生产工具，留档用）。

为什么留档：语料是仓库内的 Markdown，运行时不联网也不读 docx；但「这份 Markdown 是怎么
从官方 docx 来的」必须可复现，否则下次要扩第 11 部法时只能靠回忆。

已知的两个坑（都踩过，写在这里省下一个人两小时）：

1. **首章标题会被 info 区吞掉**：只从第一个「第X条」开始写正文时，「第一章 总则」落在
   info 区，于是首章全部条文的 chapter 为空。自检表现为「章数少 1」且条文有章属性缺失。
   修法：起点回退到最后一段连续的结构标题（编/分编/章/节）。
2. **docx 段落靠 `</w:p>` 分界**：直接剥标签会把整篇粘成一行，条文切分全废。

用法（本机中文 stdout 需要 UTF-8）：
    set PYTHONIOENCODING=utf-8 && set PYTHONUTF8=1
    D:/ProgramData/anaconda3/envs/civil-qa/python.exe data/raw/单行法/_tools/convert_docx_to_md.py

输出：data/raw/单行法/<简称>/<简称>.md，逐部打印条数/缺号/重号/空条/章数供核对。
另注：公开页来源的 4 部（劳动合同法、道交法、民诉法、个保法）不是 docx，转换脚本在
本文件的 HTML 分支里，原文快照存 data/raw/单行法/_sources/*.html。
"""
from __future__ import annotations

import html
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))

from app.corpus.parser import ARTICLE_RE, parse_file, validate  # noqa: E402

DOCX_SRC = Path(r"D:/work/法律")
BASE = ROOT / "data" / "raw" / "单行法"

# (简称, 法名, 施行日, docx 文件名, 应有条数)
LAWS = [
    ("公司法", "中华人民共和国公司法", "2024-07-01", "中华人民共和国公司法_20231229.docx", 266),
    (
        "消费者权益保护法",
        "中华人民共和国消费者权益保护法",
        "2014-03-15",
        "中华人民共和国消费者权益保护法_20131025.docx",
        63,
    ),
    ("合伙企业法", "中华人民共和国合伙企业法", "2007-06-01", "中华人民共和国合伙企业法_20060827.docx", 109),
    ("保险法", "中华人民共和国保险法", "2015-04-24", "中华人民共和国保险法_20150424.docx", 185),
    ("著作权法", "中华人民共和国著作权法", "2021-06-01", "中华人民共和国著作权法_20201111.docx", 67),
    ("企业破产法", "中华人民共和国企业破产法", "2007-06-01", "中华人民共和国企业破产法_20060827.docx", 136),
]

BIAN = re.compile(r"^第[一二三四五六七八九十百千零〇两]+编")
FENBIAN = re.compile(r"^第[一二三四五六七八九十百千零〇两]+分编")
ZHANG = re.compile(r"^第[一二三四五六七八九十百千零〇两]+章")
JIE = re.compile(r"^第[一二三四五六七八九十百千零〇两]+节")
HEAD = re.compile(r"^第[一二三四五六七八九十百千零〇两]+[编章节]")


def norm(s: str) -> str:
    """全角空格/零宽 BOM/多余空白归一：原文里 \u3000 与 \ufeff 都会干扰条号正则。"""
    s = s.replace("\u3000", " ").replace("\ufeff", "")
    return re.sub(r"\s+", " ", s).strip()


def docx_lines(p: Path) -> list[str]:
    z = zipfile.ZipFile(str(p))
    x = z.read("word/document.xml").decode("utf-8")
    x = x.replace("</w:p>", "\n")
    x = re.sub(r"<[^>]+>", "", x)
    return html.unescape(x).splitlines()


def convert(abbr: str, law: str, eff: str, fname: str, expect: int) -> bool:
    src = DOCX_SRC / fname
    if not src.exists():
        print(f"  [x] {abbr}: 源 docx 不存在 {src}")
        return False
    lines = docx_lines(src)
    idxs = [i for i, ln in enumerate(lines) if ARTICLE_RE.match(norm(ln))]
    if not idxs:
        print(f"  [x] {abbr}: docx 里未找到任何条")
        return False

    first = idxs[0]
    start = first
    i = first - 1
    while i >= 0:
        s = norm(lines[i])
        if not s:
            i -= 1
            continue
        if HEAD.match(s):
            start = i  # 首章标题必须在正文区，否则首章条文的 chapter 为空
            i -= 1
            continue
        break

    head: list[str] = []
    for ln in lines[:start]:
        s = norm(ln)
        if not s or HEAD.match(s) or s in ("目录", "目 录"):
            continue
        if any(k in s for k in (law, "通过", "修正", "修订", "主席令", "全国人民代表")):
            head.append(s)

    out = ["# " + law, ""] + head[:6] + ["", "<!-- INFO END -->", ""]
    for ln in lines[start:]:
        s = norm(ln)
        if not s:
            continue
        if FENBIAN.match(s):
            out += ["", "### " + s, ""]
        elif BIAN.match(s):
            out += ["", "## " + s, ""]
        elif ZHANG.match(s):
            out += ["", "### " + s, ""]
        elif JIE.match(s):
            out += ["", "#### " + s, ""]
        elif ARTICLE_RE.match(s):
            out += ["", s]
        else:
            out.append(s)
    out.append("")

    d = BASE / abbr
    d.mkdir(parents=True, exist_ok=True)
    p = d / (abbr + ".md")
    p.write_text("\n".join(out), encoding="utf-8", newline="\n")

    arts = parse_file(p, law, abbr, eff)
    st = validate(arts, expect)
    chapters: list[str] = []
    for a in arts:
        if a.chapter and a.chapter not in chapters:
            chapters.append(a.chapter)
    orphan = [a.article_no for a in arts if not a.chapter]
    ok = st.total == expect and not st.missing and not st.duplicated and not orphan
    print(
        "  %-16s 条=%4d 期望=%4d 缺号=%s 重号=%s 章=%2d 无章条文=%s %s"
        % (
            abbr,
            st.total,
            expect,
            st.missing[:3],
            sorted(set(st.duplicated))[:3],
            len(chapters),
            (orphan[:5] or "无"),
            "ok" if ok else "<!>",
        )
    )
    return ok


def main() -> int:
    print("=== docx -> Markdown（本机官方 docx 6 部）===")
    bad = [abbr for abbr, law, eff, fname, expect in LAWS if not convert(abbr, law, eff, fname, expect)]
    print("不合格: %s" % (bad if bad else "无"))
    print("提示：公开页来源的 4 部（劳动合同法/道交法/民诉法/个保法）转换逻辑同本文件，")
    print("      原文快照见 data/raw/单行法/_sources/*.html；条号自检见 _tools/audit_multilaw.py。")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
