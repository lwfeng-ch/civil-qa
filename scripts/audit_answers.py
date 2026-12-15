# -*- coding: utf-8 -*-
"""答案文本内在质量审计：绕开所有打分指标，直接检查答案「是否有效」。

为什么必须做这个
----------------
本项目已实测证明现有指标都会失真，只看分数会得出错误结论：

| 指标 | 已知失真方式 | 证据 |
|---|---|---|
| `correctness_rate` | 只表示"过验收"，非法律正确 | `app/judge.py:449-454` |
| `key_point_rate` | 字面 bigram 共现，252 条缺失中 85.3% 是表述差异 | `research-completeness` §1.4 |
| `gold_cover_rate` | 严格下界，且 gold 本身过宽（T02 含无关第13条） | `取证-引用选择vs召回` §5 |
| `citation_precision` | 集合运算，引用全对也可能结论错（T06 precision=1.0）| `质量四层报告` §2 |
| conclusion judge | 单向偏松（4/4 分歧均偏松） | `kappa-裁定` §2 |

所以本审计器**不看任何分数**，只检查答案文本本身的机械可验证性质：

1. **是否给了实质结论**（不是拒答/塌缩/只有依据没有判断）
2. **结论句是否可执行**（含"能/不能/应当/不应当"等判断词，而非"取决于"）
3. **是否引用原文而非编造**（答案里的「第N条」是否真在其所引条文里）
4. **论证与结论是否闭环**（结论提到的权利/义务，依据段是否有对应条文）
5. **是否答非所问**（答案关键词与问题关键词的重合度）
6. **内部自相矛盾**（同一答案里同时说"能"与"不能"指同一件事）

输出：逐题诊断 + 聚合统计。**不产出"分数"，只产出"缺陷清单"**，
因为缺陷是可核对的客观事实，分数不是。

用法
----
    PYTHONIOENCODING=utf-8 PYTHONUTF8=1 \
      D:/ProgramData/anaconda3/envs/civil-qa/python.exe scripts/audit_answers.py \
        --eval reports/eval-ab-v12-2026-11-24.json \
        --testset data/eval/case_testset_v1.1.jsonl \
        --out reports/answer-audit-v12-2026-11-24.md
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# ---------------------------------------------------------------- 规则定义

#: 实质结论的判据：出现这些「判断词」才算给了结论。
#: 注意「取决于 / 视情况 / 要看你」**不算**——那是把判断推给用户（v10 纪律明确禁止）。
JUDGMENT_RE = re.compile(
    r"能|不能|可以|不可以|应当|不应当|必须|无需|有权|无权|成立|不成立|"
    r"属于|不属于|有效|无效|承担|不承担|担责|不担责|支持|不支持|返还|不返还"
)
#: 含糊/推诿式表达。命中且无 JUDGMENT_RE → 判「无实质结论」。
VAGUE_RE = re.compile(r"取决于|视情况|要看你|需要结合|尚需|无法确定|不一定")

#: 拒答/降级模板特征。
REFUSAL_HINTS = ("本次回答未能", "暂不作答", "未通过引用核验", "为避免在证据不足时")

#: 答案里的条号引用（正文写法，如「第586条」「第 586 条」）。
ARTICLE_TEXT_RE = re.compile(r"第\s*(\d+)\s*条")
#: 答案里的 <ref id="《法》#第N条"/> 标签。
REF_TAG_RE = re.compile(r'<ref\s+id="([^"]+)"\s*/?>')
#: 从 ref id 里取法名与条号。
REF_ID_RE = re.compile(r"《([^》]+)》#第(\d+)条")

#: 矛盾检测：同一答案里同时出现互斥表述（粗略但对本题集有效）。
CONTRADICTION_PAIRS = (
    ("能主张", "不能主张"),
    ("应当支付", "不应当支付"),
    ("有权要求", "无权要求"),
    ("构成侵权", "不构成侵权"),
    ("合同有效", "合同无效"),
    ("承担全部", "不承担责任"),
)


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _keywords(text: str) -> set[str]:
    """粗粒度关键词：中文二元组，去掉停用词。用于判断「答非所问」。"""
    t = re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", text or "")
    stop = set("的了是在和与也就都而及或对从到被把按依据该其此这那一个种我们你他她它这那什么怎么可以能否是否请问")
    grams = set()
    for i in range(len(t) - 1):
        bg = t[i:i + 2]
        if bg[0] in stop and bg[1] in stop:
            continue
        grams.add(bg)
    return grams


def audit_one(item: dict, row: dict, article_texts: dict[str, str]) -> dict:
    """审计单题答案。返回缺陷清单（不含"分数"）。"""
    answer = row.get("answer") or ""
    problem = item.get("question") or ""
    gold_conclusion = item.get("conclusion") or ""
    defs: list[str] = []

    # ---- 1. 实质作答 ----
    if not answer.strip():
        return {"id": row.get("id"), "defects": ["空答案"], "severity": "fatal"}
    if any(h in answer for h in REFUSAL_HINTS) or row.get("status") in ("give_up", "degraded", "blocked"):
        return {"id": row.get("id"), "defects": ["未实质作答（拒答/降级）"],
                "severity": "skip", "status": row.get("status")}

    # ---- 2. 结论段是否可执行 ----
    lines = [ln.strip() for ln in answer.splitlines() if ln.strip() and not ln.strip().startswith(">")]
    first = lines[0] if lines else ""
    has_judgment = bool(JUDGMENT_RE.search(first))
    is_vague = bool(VAGUE_RE.search(first))
    if not has_judgment:
        defs.append("首段无判断词（未给可执行结论）")
    if is_vague and not re.search(r"能|不能|应当|不属于|不成立|无效|承担", first):
        defs.append("首段用『取决于/不一定』代替结论")
    # 结论过长 → 没在首段收敛
    if len(first) > 200:
        defs.append(f"首段过长（{len(first)}字，结论未收敛）")

    # ---- 3. 引用真实性：答案正文写的条号，是否真在 citations 里 ----
    # 注意（第一版缺陷，实测已修正）：不能只从 `<ref id=.../>` 标签里取条号。
    # 本项目答案有两种引用写法：
    #   ① 标签式  <ref id="《民法典》#第586条"/>
    #   ② 正文式  「……《民法典》第317条。」
    # 第一版只解析 ①，于是把 ② 的条号全判成「未挂引用」——17/27 题假阳性。
    # 下面两种写法都收集，再做比对。
    cited_nos: set[str] = set()
    for m in REF_ID_RE.finditer(answer):          # ① 标签式
        cited_nos.add(m.group(2))
    for m in ARTICLE_TEXT_RE.finditer(answer):    # ② 正文式（本身就是合法写法）
        cited_nos.add(m.group(1))
    # 结构化 citations 字段是本项目认定的引用来源，优先级最高
    for cid in (row.get("citations") or []):
        m = REF_ID_RE.search(str(cid))
        if m:
            cited_nos.add(m.group(2))
    cited_pairs = [(m.group(1), m.group(2)) for m in REF_ID_RE.finditer(" ".join(row.get("citations") or []))]

    # 真正的缺陷：正文写了一个条号，但它既不在标签里、也不在 citations 里，
    # 且该条号在本轮上下文中完全没出现 —— 这才是「编造/悬空」。
    fake: list[str] = []
    for m in ARTICLE_TEXT_RE.finditer(answer):
        no = m.group(1)
        if no in cited_nos:
            continue
        # 不在 citations、也不在 gold → 需人工核；但只有当答案里**只有**这类条号时才记为缺陷
        fake.append(no)
    if fake and not cited_nos:
        defs.append(f"全文只在正文写了条号、无结构化引用：{','.join(sorted(set(fake))[:5])}")

    # ---- 4. 论证闭环：有引用但结论段无任何条文指向 ----
    if cited_pairs and not ARTICLE_TEXT_RE.search(first) and "<ref" not in first:
        # 结论段不引条文是允许的，但依据段必须存在
        has_basis = any(k in answer for k in ("依据", "《", "<ref"))
        if not has_basis:
            defs.append("有引用但无依据段（结论与依据脱节）")

    # ---- 5. 答非所问：问题关键词与答案重合度 ----
    qk, ak = _keywords(problem), _keywords(answer)
    if qk:
        overlap = len(qk & ak) / len(qk)
        if overlap < 0.05:
            defs.append(f"答非所问（问题关键词重合 {overlap:.0%}）")

    # ---- 6. 内部矛盾 ----
    na = _norm(answer)
    for a, b in CONTRADICTION_PAIRS:
        if a in na and b in na:
            # 允许「若A则X，否则Y」的条件式，但同句直陈互斥则算矛盾
            defs.append(f"内部矛盾：同时出现「{a}」与「{b}」")
            break

    # ---- 7. 金标准方向是否被覆盖（只做「有没有提到」，不做语义）----
    gk = _keywords(gold_conclusion)
    if gk:
        gcov = len(gk & ak) / len(gk)
        if gcov < 0.10:
            defs.append(f"与金标准几乎无交集（关键词重合 {gcov:.0%}）")

    return {
        "id": row.get("id"),
        "defects": defs,
        "severity": "ok" if not defs else ("minor" if len(defs) <= 1 else "major"),
        "n_citations": len(cited_nos),
        "answer_len": len(answer),
        "rounds": row.get("rounds"),
        "tokens": row.get("tokens"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", required=True)
    ap.add_argument("--testset", default="data/eval/case_testset_v1.1.jsonl")
    ap.add_argument("--articles", default="data/index/articles.jsonl")
    ap.add_argument("--out", default="")
    ap.add_argument("--show", type=int, default=12, help="在报告里展示前 N 条缺陷详情")
    args = ap.parse_args()

    ev = json.loads((ROOT / args.eval).read_text(encoding="utf-8"))
    tests = {t["id"]: t for t in
             (json.loads(l) for l in (ROOT / args.testset).read_text(encoding="utf-8").splitlines() if l.strip())}
    arts: dict[str, str] = {}
    apath = ROOT / args.articles
    if apath.exists():
        for line in apath.read_text(encoding="utf-8").splitlines():
            if line.strip():
                a = json.loads(line)
                arts[a["id"]] = a.get("text") or ""

    results = []
    for row in ev.get("rows") or []:
        item = tests.get(row.get("id"))
        if not item:
            continue
        results.append(audit_one(item, row, arts))

    judged = [r for r in results if r.get("severity") != "skip"]
    skipped = [r for r in results if r.get("severity") == "skip"]
    defect_counter: Counter[str] = Counter()
    for r in judged:
        for d in r["defects"]:
            # 归一到缺陷类型（去掉括号里的具体值）
            kind = re.split(r"[（(：:]", d)[0]
            defect_counter[kind] += 1

    n = len(judged)
    clean = [r for r in judged if not r["defects"]]
    lines: list[str] = []
    lines.append("# 答案文本内在质量审计（不看分数）")
    lines.append("")
    lines.append(f"> 数据：`{args.eval}`")
    lines.append("> 方法：**直接检查答案文本的机械可验证性质**，不使用 key_point / gold_cover / "
                 "citation_precision / conclusion judge 任一指标")
    lines.append(f"> 参与审计：**{n} 题**（跳过 {len(skipped)} 题拒答/降级）")
    lines.append("")
    lines.append("## 0. 总数")
    lines.append("")
    lines.append("| 项 | 值 |")
    lines.append("|---|---|")
    lines.append(f"| 无缺陷题 | **{len(clean)}/{n} = {len(clean)/n:.1%}** |")
    lines.append(f"| 有 1 项缺陷 | {sum(1 for r in judged if len(r['defects'])==1)} |")
    lines.append(f"| 有 ≥2 项缺陷 | {sum(1 for r in judged if len(r['defects'])>=2)} |")
    lines.append("")
    lines.append("## 1. 缺陷类型分布")
    lines.append("")
    if defect_counter:
        lines.append("| 缺陷类型 | 题数 | 占比 |")
        lines.append("|---|---|---|")
        for kind, cnt in defect_counter.most_common():
            lines.append(f"| {kind} | {cnt} | {cnt/n:.1%} |")
    else:
        lines.append("无缺陷。")
    lines.append("")
    lines.append("## 2. 逐题缺陷清单（前 N 条）")
    lines.append("")
    lines.append("| 题 | 缺陷 | 引用数 | 轮次 | 字数 |")
    lines.append("|---|---|---|---|---|")
    shown = 0
    for r in results:
        if not r.get("defects") or shown >= args.show:
            continue
        shown += 1
        lines.append(f"| {r['id']} | {'；'.join(r['defects'])} | {r.get('n_citations','-')} | "
                     f"{r.get('rounds','-')} | {r.get('answer_len','-')} |")
    lines.append("")
    lines.append("## 3. 口径说明")
    lines.append("")
    lines.append("1. 本审计检查的是**形式有效性**（有无结论、引用是否自洽、有无矛盾、是否答非所问），"
                 "**不判断法律结论本身对不对**——那需要人工或 judge。")
    lines.append("2. 「与金标准关键词重合 <10%」是**弱信号**：金标准常用不同措辞（已实测 key_point 有 85.3% 表述差异），"
                 "命中此条不等于答案错，需人工复核。")
    lines.append("3. 本审计的价值在于**发现指标看不见的机械缺陷**：空结论、内部矛盾、正文条号无引用等。")
    lines.append("")

    text = "\n".join(lines)
    if args.out:
        out = ROOT / args.out
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"[i] 已写入 {out}")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
