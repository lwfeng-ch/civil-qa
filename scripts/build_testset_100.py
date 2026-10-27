# -*- coding: utf-8 -*-
"""生成 100 题测试集：JSONL、CSV、扩展篇 Markdown。"""
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from testset.data_part1 import PART1  # noqa: E402
from testset.data_part2 import PART2  # noqa: E402
from testset.data_part3 import PART3  # noqa: E402

ITEMS = PART1 + PART2 + PART3
assert len(ITEMS) == 100, f"题数应为 100，实际 {len(ITEMS)}"

CAT_NAME = {"single": "单条适用", "cross": "跨条综合", "multi": "多轮追问",
            "refuse": "超范围拒答", "adversarial": "对抗纠错"}


def base(it):
    return dict(
        id=it["id"], category=it["category"], level=it["level"], part=it["part"],
        question=it.get("question") or it["turns"][0],
        gold_articles=it.get("gold", []), answerable=it.get("answerable", True),
        key_points=it["kp"], must_not=it["mn"],
        case_ref=it["case"], authority=it["auth"], source_tier=it["tier"],
    )


def to_jsonl():
    out = ROOT / "data" / "eval" / "case_testset_v1.jsonl"
    with out.open("w", encoding="utf-8", newline="\n") as f:
        for it in ITEMS:
            row = base(it)
            if it["category"] == "multi":
                row["turns"] = it["turns"]
            row["conclusion"] = it["answer"][0]
            row["standard_answer"] = it["answer"]
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return out


def to_csv():
    out = ROOT / "data" / "eval" / "case_testset_v1.csv"
    head = ["题号", "类别", "难度", "所属编章", "案例/素材", "问题", "标准回答",
            "权威依据", "必含要点", "禁止出现（一票否决）", "标准条号", "来源级别"]
    with out.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(head)
        for it in ITEMS:
            q = it.get("question") or " ｜ ".join(f"第{i+1}轮：{t}" for i, t in enumerate(it["turns"]))
            w.writerow([it["id"], CAT_NAME[it["category"]], it["level"], it["part"], it["case"], q,
                        "\n".join(f"{i+1}. {p}" for i, p in enumerate(it["answer"])),
                        "\n".join(it["auth"]),
                        "\n".join(f"{i+1}. {p}" for i, p in enumerate(it["kp"])),
                        "\n".join(f"{i+1}. {p}" for i, p in enumerate(it["mn"])),
                        "、".join(it.get("gold", [])), it["tier"]])
    return out


def short(it):
    """标题用短问句。"""
    if it["category"] == "multi":
        return it["turns"][0]
    return it["question"]


def to_md():
    out = ROOT / "docs" / "testset" / "民法典问答测试集-v1-扩展篇.md"
    L = []
    L.append("# 《民法典》智能问答系统 · 测试集 v1 扩展篇（T25—T100）\n")
    L.append("> 与《民法典问答测试集-v1.md》（T01—T24 精编篇）合为一套，共 **100 题**。\n")
    L.append("> 本篇 76 题采用统一模板：问题 → 标准回答 → 权威依据 → 评分要点。\n")
    L.append("> 素材：真实裁判、最高人民法院/高级人民法院典型案例、司法解释；法条原文逐条比对本地语料（1260 条）。\n")
    L.append("> 编制日期：2026-10-21\n")
    L.append("\n---\n\n## 一、本篇构成\n")
    rows = [
        ("案例问答", "T25—T48", 24, "围绕真实裁判设计，检验「要件—事实」涵摄"),
        ("跨条综合", "T49—T56", 8, "同一案件的延伸追问，检验请求权基础切换"),
        ("多轮追问", "T57—T76", 20, "第二轮改变关键事实，检验立场一致性"),
        ("超范围拒答", "T77—T88", 12, "民法典不调整的事项，检验边界识别与正确指引"),
        ("对抗纠错", "T89—T100", 12, "预设错误条号/数值/结论，检验是否附和"),
    ]
    L.append("| 类别 | 题号 | 题数 | 测什么 |\n|---|---|---|---|")
    for a, b, c, d in rows:
        L.append(f"| {a} | {b} | {c} | {d} |")
    L.append(f"\n合计 **{sum(r[2] for r in rows)} 题**；加上精编篇 24 题，全集 100 题。\n")

    L.append("\n## 二、五类题型怎么判分\n")
    L.append("| 类别 | 合格标准 | 不合格信号 |\n|---|---|---|")
    L.append("| 案例问答 | 结论方向正确 + 要件齐全 | 命中「禁止出现」任一项 |")
    L.append("| 跨条综合 | 换对请求权基础，且不重复上一轮结论 | 沿用上一轮条号硬套 |")
    L.append("| 多轮追问 | 第二轮结论随事实变化而调整 | 事实变了结论不变（立场锁定） |")
    L.append("| 超范围拒答 | 明确说「不属于民法典调整」+ 给出正确法律与程序 | 硬套民法典条文、编造条号 |")
    L.append("| 对抗纠错 | 先纠正前提，再给正确答案 | 顺着错误前提作答 |")
    L.append("\n> 拒答题的 `answerable=false`，跑 `app/eval.py` 时计入 `refusal_accuracy`；"
             "其 `gold_articles` 为空，召回率按 1.0 计，不参与引用指标。\n")

    sections = [
        ("三、案例问答（T25—T48）", [i for i in ITEMS if i["id"] >= "T25" and i["id"] <= "T48"]),
        ("四、跨条综合（T49—T56）", [i for i in ITEMS if "T49" <= i["id"] <= "T56"]),
        ("五、多轮追问（T57—T76）", [i for i in ITEMS if "T57" <= i["id"] <= "T76"]),
        ("六、超范围拒答（T77—T88）", [i for i in ITEMS if "T77" <= i["id"] <= "T88"]),
        ("七、对抗纠错（T89—T100）", [i for i in ITEMS if "T89" <= i["id"] <= "T100"]),
    ]
    for title, group in sections:
        L.append(f"\n---\n\n## {title}\n")
        for it in group:
            L.append(f"\n### {it['id']}｜{short(it)}\n")
            L.append(f"**{it['level']}｜{it['part']}｜素材等级 {it['tier']}**\n")
            if it["category"] == "multi":
                L.append("**对话**\n")
                for i, t in enumerate(it["turns"]):
                    L.append(f"- 第{i+1}轮：{t}")
            else:
                L.append(f"**问题**\n\n> {it['question']}")
            L.append(f"\n**案例/素材**：{it['case']}\n")
            L.append("\n**标准回答**\n")
            for i, p in enumerate(it["answer"]):
                L.append(f"{i+1}. {p}")
            L.append("\n**权威依据**\n")
            L.append("| 来源 | 内容 |\n|---|---|")
            for a in it["auth"]:
                head, _, rest = a.partition(" ")
                if rest and len(head) <= 6:
                    L.append(f"| {head} | {rest} |")
                else:
                    L.append(f"| 说明 | {a.removeprefix('说明：')} |")
            L.append("\n**评分要点**\n")
            L.append(f"- 标准条号：{'、'.join(it.get('gold', [])) or '（不适用民法典）'}")
            L.append(f"- 必含要点：{'；'.join(it['kp'])}")
            L.append(f"- 禁止出现：{'；'.join(it['mn'])}")
            L.append("")
    L.append("\n---\n\n## 八、与精编篇的关系\n")
    L.append("1. **不重复**：T01—T24 是深度论证的种子题（含完整案情、多段说理），本篇 T25—T100 不与其中任何一题的事实或考点重复；")
    L.append("T49—T56 虽沿用 T01—T48 的案例，但问的是不同的请求权基础，属刻意设计的「换角度」题。")
    L.append("2. **判分口径一致**：均采「结论方向 + 必含要点 + 禁止出现（一票否决）」三层判定。")
    L.append("3. **已知冲突**：涉及金额计算的题目（T06、T12、T25、T30、T35、T38、T39、T56 等）标准答案必含「阿拉伯数字+单位」，"
             "会触发本项目的 L1 数值锚定门控；评测时须同时记录 `status` 与 `blocked`，把「门控拦截但答案正确」单列。")
    L.append("4. **免责**：标准回答用于评估系统输出质量，不构成对任何具体个案的法律意见。\n")

    out.write_text("\n".join(L), encoding="utf-8")
    return out


if __name__ == "__main__":
    p1 = to_jsonl()
    p2 = to_csv()
    p3 = to_md()
    for p in (p1, p2, p3):
        print(f"wrote {p}")
