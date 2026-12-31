"""法律文本结构化解析：按「编 / 分编 / 章 / 节 / 条」切分，以条为最小单元。"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable


ARTICLE_RE = re.compile(r"^第([一二三四五六七八九十百千零〇两]+)条[\s\u3000]*(.*)$")
HEADING_RE = re.compile(r"^(#{1,6})\s*(.*?)\s*$")
PART_RE = re.compile(r"^第([一二三四五六七八九十百千零〇两]+)编[\s\u3000]*(.*)$")
SUBPART_RE = re.compile(r"^第([一二三四五六七八九十百千零〇两]+)分编[\s\u3000]*(.*)$")
CHAPTER_RE = re.compile(r"^第([一二三四五六七八九十百千零〇两]+)章[\s\u3000]*(.*)$")
SECTION_RE = re.compile(r"^第([一二三四五六七八九十百千零〇两]+)节[\s\u3000]*(.*)$")


# 这批司法解释的末条与网页附录之间没有标题。只在确认末行是来源链接时
# 识别已核实的附录起点，避免误删施行日期后另起段的过渡规定。
_FOOTER_STARTS = (
    "最高人民法院发布民法典合同编通则司法解释相关典型案例",
    "最高法相关部门负责人就民法典婚姻家庭编司法解释（二）答记者问",
    "最高法民一庭负责人就民法典侵权责任编司法解释（一）答记者问",
    "Notice: The content above (including the pictures and videos if any) is uploaded and posted by a user of NetEase Hao,",
    "最高人民法院关于审理建筑物区分所有权纠纷案件适用法律若干问题的解释（2020）",
)


def article_body(text: str) -> str:
    """兼容未重建的旧索引，原始文件中的出处保留供核对。"""
    if not text or "> 来源：" not in text:
        return text
    body, _, source = text.rstrip().rpartition("\n")
    if not body.strip() or not re.fullmatch(r"> 来源：https?://\S+", source):
        return text
    for marker in _FOOTER_STARTS:
        body = body.partition("\n" + marker)[0]
    return body.rstrip()


@dataclass
class Article:
    law: str
    law_abbr: str
    article_no: int
    article_no_cn: str
    text: str
    part: str = ""
    subpart: str = ""
    chapter: str = ""
    section: str = ""
    # 按法检索的稳定 key（法名简称，不含书名号）。与 law_abbr 同值但语义独立：
    # law_abbr 是展示/引用用的简称，statute 是落库后 SQL 过滤与建索引的 key，
    # 改展示写法时不必动索引。法名是**软维度**，不得升级为检索层硬过滤。
    statute: str = ""
    effective_date: str = ""
    status: str = "现行有效"
    source_file: str = ""

    @property
    def id(self) -> str:
        return f"《{self.law_abbr}》#第{self.article_no}条"

    @property
    def citation(self) -> str:
        return f"《{self.law}》第{self.article_no_cn}条"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["id"] = self.id
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Article":
        article = cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})
        article.text = article_body(article.text)
        # 旧读取仍补默认值、重建 ID。严格核验需区分源行缺项，标记不参与序列化。
        if not d.get("status") or d.get("id") != article.id:
            article._invalid_source = True
        return article

    def context_label(self) -> str:
        bits = [b for b in (self.part, self.subpart, self.chapter, self.section) if b]
        return " / ".join(bits)


@dataclass
class ParseStats:
    total: int = 0
    unique: int = 0
    first_no: int | None = None
    last_no: int | None = None
    missing: list[int] = field(default_factory=list)
    duplicated: list[int] = field(default_factory=list)
    by_file: dict[str, int] = field(default_factory=dict)

    def ok(self) -> bool:
        return not self.missing and not self.duplicated


def parse_file(path: str | Path, law: str, law_abbr: str, effective_date: str = "") -> list[Article]:
    p = Path(path)
    lines = p.read_text(encoding="utf-8").splitlines()

    part = subpart = chapter = section = ""
    articles: list[Article] = []
    cur_no: int | None = None
    cur_cn = ""
    buf: list[str] = []
    cur_ctx: dict[str, str] = {}
    law_title_seen = False

    def flush() -> None:
        nonlocal cur_no, buf
        if cur_no is None:
            return
        text = "\n".join(x.strip() for x in buf).strip()
        text = re.sub(r"\n{3,}", "\n\n", text)
        articles.append(
            Article(
                law=law,
                law_abbr=law_abbr,
                article_no=cur_no,
                article_no_cn=cur_cn,
                text=article_body(text),
                part=cur_ctx.get("part", ""),
                subpart=cur_ctx.get("subpart", ""),
                chapter=cur_ctx.get("chapter", ""),
                section=cur_ctx.get("section", ""),
                statute=law_abbr,
                effective_date=effective_date,
                source_file=p.name,
            )
        )
        cur_no = None
        buf = []

    for raw in lines:
        line = raw.rstrip()
        if not line.strip():
            if cur_no is not None:
                buf.append("")
            continue
        if line.strip().startswith("<!--"):
            continue

        h = HEADING_RE.match(line)
        if h:
            flush()
            title = h.group(2).strip()
            if not title:
                # 空标题（如孤立的「##」）只用于分节，不改变层级上下文
                continue
            m = SUBPART_RE.match(title)
            if m:
                subpart = title
                chapter = section = ""
            elif PART_RE.match(title):
                part, subpart, chapter, section = title, "", "", ""
            elif CHAPTER_RE.match(title):
                chapter, section = title, ""
            elif SECTION_RE.match(title):
                section = title
            else:
                # 编名（本语料写作「# 总则」「# 合同编」，不带「第X编」前缀）
                if title.startswith("中华人民共和国") and not law_title_seen:
                    law_title_seen = True
                elif title:
                    part, subpart, chapter, section = title, "", "", ""
            continue

        m = ARTICLE_RE.match(line.strip())
        if m:
            flush()
            cur_cn = f"第{m.group(1)}条"
            cur_no = _parse_no(m.group(1))
            cur_ctx = {"part": part, "subpart": subpart, "chapter": chapter, "section": section}
            rest = m.group(2).strip()
            buf = [rest] if rest else []
            continue

        if cur_no is not None:
            buf.append(line)

    flush()
    return articles


def _parse_no(cn: str) -> int:
    from .cn_number import cn_to_int

    return cn_to_int(cn)


def parse_dir(
    raw_dir: str | Path,
    law: str,
    law_abbr: str,
    effective_date: str = "",
    pattern: str = "*.md",
) -> list[Article]:
    files = sorted(Path(raw_dir).glob(pattern))
    if not files:
        raise FileNotFoundError(f"语料目录为空: {raw_dir}")
    out: list[Article] = []
    for f in files:
        out.extend(parse_file(f, law, law_abbr, effective_date))
    out.sort(key=lambda a: a.article_no)
    return out


def validate(articles: Iterable[Article], expected_total: int | None = None) -> ParseStats:
    items = list(articles)
    nos = [a.article_no for a in items]
    stats = ParseStats(total=len(items), unique=len(set(nos)))
    stats.first_no = min(nos) if nos else None
    stats.last_no = max(nos) if nos else None
    seen: set[int] = set()
    for n in nos:
        if n in seen:
            stats.duplicated.append(n)
        seen.add(n)
    if nos:
        upper = expected_total or max(nos)
        stats.missing = [i for i in range(1, upper + 1) if i not in seen]
    by_file: dict[str, int] = {}
    for a in items:
        by_file[a.source_file] = by_file.get(a.source_file, 0) + 1
    stats.by_file = by_file
    return stats


def save_jsonl(articles: Iterable[Article], path: str | Path) -> int:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with p.open("w", encoding="utf-8", newline="\n") as f:
        for a in articles:
            f.write(json.dumps(a.to_dict(), ensure_ascii=False) + "\n")
            n += 1
    return n


def load_jsonl(path: str | Path) -> list[Article]:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"索引不存在: {p}，请先执行 `python -m app.cli ingest`")
    out: list[Article] = []
    with p.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(Article.from_dict(json.loads(line)))
    return out


# ---------------- 多法语料（扩语料 2026-11-14） ----------------
#
# 民法典之外的单行法登记表。放在代码而不是 config.yaml 的理由：
# `app/config.py::_apply` 对未知键直接抛 ConfigError（这是有意的，见
# tests/test_config_validation.py），新增 `corpus.laws:` 必须同时改 config.py；
# 本线写域不含 config.py，故先用模块级登记表，ingest 侧只需改一行调用。


@dataclass
class LawSource:
    """一部单行法的语料来源（仓库内 Markdown，不依赖运行时联网）。"""

    dir: str
    law: str
    law_abbr: str
    effective_date: str = ""
    expected_total: int = 0
    note: str = ""


# 每部法都以官方发布文本为准，逐部做过条号连续性自检；来源与核对过程见
# reports/扩语料-2026-11-14.md。**不得用编造条文充数**——这是本线唯一的致命错误。
STATUTE_SOURCES: tuple[LawSource, ...] = (
    LawSource("data/raw/单行法/劳动合同法", "中华人民共和国劳动合同法", "劳动合同法",
              "2008-01-01", 98, "T77 类劳动争议的规范依据"),
    LawSource("data/raw/单行法/消费者权益保护法", "中华人民共和国消费者权益保护法", "消费者权益保护法",
              "2014-03-15", 63, "惩罚性赔偿、格式条款（与民法典 1207/496 分工）"),
    LawSource("data/raw/单行法/道路交通安全法", "中华人民共和国道路交通安全法", "道路交通安全法",
              "2021-04-29", 124, "交通事故责任与民法典 1208 的衔接"),
    LawSource("data/raw/单行法/民事诉讼法", "中华人民共和国民事诉讼法", "民事诉讼法",
              "2024-01-01", 306, "执行程序（T83 类）"),
    LawSource("data/raw/单行法/公司法", "中华人民共和国公司法", "公司法",
              "2024-07-01", 266, "公司治理与股权（T79 类）"),
    LawSource("data/raw/单行法/个人信息保护法", "中华人民共和国个人信息保护法", "个人信息保护法",
              "2021-11-01", 74, "行政罚款与过错推定（T88 类）"),
    # ---- 加做 4 部（2026-11-15 补登记）----
    # 这 4 部此前只落盘、未登记、未出题（见 reports/扩语料-2026-11-14.md §2.4 与 §10.2）。
    # 条数与生效日期都按原文复核：条数取原文条号连续性自检结果，effective_date 只填原文
    # 附则明载的施行日。四部的末条原文都明载了施行日（合伙企业法第 109 条、企业破产法
    # 第 136 条、保险法第 185 条、著作权法第 67 条），故四部都可填。
    # **限定**：保险法（2015 年第三次修正本）与著作权法（2020 年第三次修正本）的语料是
    # 修正文本，末条载明的是**原始施行日**；修正决定的施行日在语料里确实没有载明，已在
    # 对应 note 里注明，不要读成「现行版本自该日施行」。核对过程见
    # reports/扩语料-加做4部-2026-11-15.md 与 reports/扩语料-加做4部-生效日期-2026-11-15.md。
    LawSource("data/raw/单行法/合伙企业法", "中华人民共和国合伙企业法", "合伙企业法",
              "2007-06-01", 109, "合伙人对外无限连带（第 38/39 条，加做）"),
    LawSource("data/raw/单行法/保险法", "中华人民共和国保险法", "保险法",
              "2009-10-01", 185, "如实告知与不可抗辩（第 16 条）、免责条款提示说明（第 17 条）；"
              "第 185 条原文载「本法自2009年10月1日起施行」，故填**原始施行日**；"
              "语料为 2015 年第三次修正本，修正决定施行日原文未载（加做）"),
    LawSource("data/raw/单行法/著作权法", "中华人民共和国著作权法", "著作权法",
              "1991-06-01", 67, "委托创作归属（第 19 条）、侵权赔偿与法定赔偿区间（第 54 条）；"
              "第 67 条原文载「本法自1991年6月1日起施行」，故填**原始施行日**；"
              "语料为 2020 年第三次修正本，修正决定施行日原文未载（加做）"),
    LawSource("data/raw/单行法/企业破产法", "中华人民共和国企业破产法", "企业破产法",
              "2007-06-01", 136, "破产原因与申请（第 2/7 条）、破产撤销权（第 31/34 条，加做）"),
    # ---- 司法解释 13 部（2026-11-24 登记，需求驱动）----
    # 依据：`docs/specs/司法解释收录需求清单-2026-11-22.md` 逐题盘点——题集答案直接依赖
    # 这些解释中的规则（如「违约金超损失 30%」出自合同编通则解释第 65 条、民法典无此规定；
    # 婚前首付+共同还贷分割出自婚姻家庭编解释一第 78 条），而此前语料未收录，
    # 模型只能回答「不在本系统语料内」。条文来源与逐部条号连续性自检见
    # `reports/司法解释扩语料-2026-11-22.md`；解析器兼容性已用 parse_dir 逐部实测（13/13 通过）。
    # `effective_date` 取原文「自…起施行」；两部文本未载施行条款（2020 年 12 月修正批次），
    # 按修正决定随民法典配套解释于 2021-01-01 施行登记，note 已注明属推断。
    LawSource("data/raw/司法解释/合同编通则解释",
              "最高人民法院关于适用《中华人民共和国民法典》合同编通则若干问题的解释",
              "合同编通则解释", "2023-12-05", 69, "法释〔2023〕13号；违约金 30% 口径（第 65 条）、以物抵债、情势变更（V06/T12/T99）"),
    LawSource("data/raw/司法解释/婚姻家庭编解释一",
              "最高人民法院关于适用《中华人民共和国民法典》婚姻家庭编的解释（一）",
              "婚姻家庭编解释一", "2021-01-01", 91, "法释〔2020〕22号；婚前首付+共同还贷分割（第 78 条）、虚构债务（第 34 条）、亲子鉴定推定（第 39 条，V09/T15/T35）"),
    LawSource("data/raw/司法解释/婚姻家庭编解释二",
              "最高人民法院关于适用《中华人民共和国民法典》婚姻家庭编的解释（二）",
              "婚姻家庭编解释二", "2025-02-01", 23, "法释〔2025〕1号；同居析产、抢夺藏匿子女等新规"),
    LawSource("data/raw/司法解释/担保制度解释",
              "最高人民法院关于适用《中华人民共和国民法典》有关担保制度的解释",
              "担保制度解释", "2021-01-01", 71, "法释〔2020〕28号；保证方式推定（第 25/26 条）、非典型担保（第 68-70 条，T07/T60/T91）"),
    LawSource("data/raw/司法解释/涉彩礼规定",
              "最高人民法院关于审理涉彩礼纠纷案件适用法律若干问题的规定",
              "涉彩礼规定", "2024-02-01", 7, "法释〔2024〕1号；彩礼返还的三类情形（第 5/6 条，T17）"),
    LawSource("data/raw/司法解释/民间借贷规定",
              "最高人民法院关于审理民间借贷案件适用法律若干问题的规定",
              "民间借贷规定", "2021-01-01", 31, "法释〔2020〕17号第二次修正；LPR 四倍上限在第 25 条（T30）；文本未载施行条款，日期按 2020-12-23 修正决定推断"),
    LawSource("data/raw/司法解释/时间效力规定",
              "最高人民法院关于适用《中华人民共和国民法典》时间效力的若干规定",
              "时间效力规定", "2021-01-01", 28, "法释〔2020〕15号；溯及适用与旧法衔接（第 15/19 条，SC13/SC14）"),
    LawSource("data/raw/司法解释/人身损害赔偿解释",
              "最高人民法院关于审理人身损害赔偿案件适用法律若干问题的解释",
              "人身损害赔偿解释", "2022-05-01", 24, "法释〔2022〕14号修正；残疾/死亡赔偿金计算标准（第 12/15 条）"),
    LawSource("data/raw/司法解释/城镇房屋租赁合同解释",
              "最高人民法院关于审理城镇房屋租赁合同纠纷案件具体应用法律若干问题的解释",
              "城镇房屋租赁合同解释", "2021-01-01", 16, "2020 修正；转租、装饰装修物处理（第 14 条等）；文本未载施行条款，日期按 2020-12-23 修正决定推断"),
    LawSource("data/raw/司法解释/建筑物区分所有权解释",
              "最高人民法院关于审理建筑物区分所有权纠纷案件适用法律若干问题的解释",
              "建筑物区分所有权解释", "2009-10-01", 19, "2020 修正；业主共有部分与车位（第 2/3 条）；原文载原始施行日 2009-10-01（与保险法/著作权法先例一致），修正决定施行日原文未载"),
    LawSource("data/raw/司法解释/人脸识别规定",
              "最高人民法院关于审理使用人脸识别技术处理个人信息相关民事案件适用法律若干问题的规定",
              "人脸识别规定", "2021-08-01", 16, "法释〔2021〕15号；人脸信息属敏感个人信息、单独同意（第 2/10 条，T13）"),
    LawSource("data/raw/司法解释/继承编解释一",
              "最高人民法院关于适用《中华人民共和国民法典》继承编的解释（一）",
              "继承编解释一", "2021-01-01", 45, "法释〔2020〕23号；必留份、遗嘱形式要件（第 25/28 条）"),
    LawSource("data/raw/司法解释/侵权责任编解释一",
              "最高人民法院关于适用《中华人民共和国民法典》侵权责任编的解释（一）",
              "侵权责任编解释一", "2024-09-27", 26, "法释〔2024〕12号；监护人责任、用人单位责任、机动车责任（T20/T47 类）"),
)


def parse_sources(sources: Iterable[LawSource], root: str | Path = ".") -> list[Article]:
    """按登记表解析多部法（不排序：调用方按法分组后再排序）。"""
    out: list[Article] = []
    for src in sources:
        out.extend(parse_dir(Path(root) / src.dir, src.law, src.law_abbr, src.effective_date))
    return out


def parse_corpus(
    corpus_cfg,
    root: str | Path = ".",
    extra: Iterable[LawSource] | None = None,
) -> tuple[list[Article], dict[str, ParseStats]]:
    """解析「民法典 + 单行法」，并逐部做条号连续性自检。

    硬约束：**任何一部法条号不连续/重复就直接抛错**，不入库。扩语料的唯一致命错误
    是编造条文，而缺条与重号是它最直接的形态；在入库前拦下，比事后人工核对
    1400 条可靠得多。

    `corpus_cfg` 只用到 raw_dir / law_name / law_abbr / effective_date / expected_total
    五个属性（鸭子类型），因此不必 import app.config，也不会形成循环依赖。
    """
    root = Path(root)
    expected = getattr(corpus_cfg, "expected_total", 0) or None
    base = parse_dir(
        root / corpus_cfg.raw_dir,
        corpus_cfg.law_name,
        corpus_cfg.law_abbr,
        corpus_cfg.effective_date,
    )
    stats: dict[str, ParseStats] = {corpus_cfg.law_abbr: validate(base, expected)}
    articles = list(base)
    for src in (STATUTE_SOURCES if extra is None else extra):
        got = parse_dir(root / src.dir, src.law, src.law_abbr, src.effective_date)
        st = validate(got, src.expected_total or None)
        stats[src.law_abbr] = st
        if not st.ok():
            raise ValueError(
                f"{src.law_abbr} 条号不连续，拒绝入库："
                f"缺号 {st.missing[:5]} 重复 {sorted(set(st.duplicated))[:5]}"
            )
        articles.extend(got)
    return articles, stats


def group_by_law(articles: Iterable[Article]) -> dict[str, list[Article]]:
    """按法分组（key 用 statute，缺失时回落到 law_abbr）。"""
    groups: dict[str, list[Article]] = {}
    for art in articles:
        groups.setdefault(art.statute or art.law_abbr, []).append(art)
    for items in groups.values():
        items.sort(key=lambda a: a.article_no)
    return groups
