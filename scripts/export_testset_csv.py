# -*- coding: utf-8 -*-
"""把 case_testset_v1.jsonl 导出为 CSV，供生成 Excel 记录表使用（纯数据搬运，不改内容）。"""
import csv
import json
from pathlib import Path

PART = {
    "T01": "总则编·第二章 自然人", "T02": "总则编·第二章 自然人",
    "T03": "物权编·第十四章 居住权", "T04": "物权编·第六章 业主的建筑物区分所有权",
    "T05": "物权编·第九章 所有权取得的特别规定",
    "T06": "合同编·第八章 违约责任", "T07": "合同编·第十三章 保证合同",
    "T08": "合同编·第四章 合同的履行", "T09": "合同编·第二章 合同的订立",
    "T10": "合同编·第四章 合同的履行", "T11": "合同编·第十四章 租赁合同",
    "T12": "合同编·第八章 违约责任",
    "T13": "人格权编·第六章 隐私权和个人信息保护", "T14": "人格权编·第四章 肖像权",
    "T15": "婚姻家庭编·第三章 家庭关系", "T16": "婚姻家庭编·第四章 离婚",
    "T17": "婚姻家庭编·第二章 结婚",
    "T18": "继承编·第三章 遗嘱继承和遗赠", "T19": "继承编·第二章 法定继承",
    "T20": "侵权责任编·第十章 建筑物和物件损害责任",
    "T21": "侵权责任编·第一章 一般规定", "T22": "侵权责任编·第五章 机动车交通事故责任",
    "T23": "侵权责任编·第五章 机动车交通事故责任",
    "T24": "侵权责任编·第九章 饲养动物损害责任",
}

HEADER = ["题号", "难度", "所属编章", "案例素材", "问题", "标准回答",
          "权威依据", "必含要点", "禁止出现（一票否决）", "标准条号", "来源级别"]

src = Path("data/eval/case_testset_v1.jsonl")
dst = Path("data/eval/case_testset_v1.csv")
items = [json.loads(l) for l in src.read_text(encoding="utf-8").splitlines() if l.strip()]

with dst.open("w", encoding="utf-8", newline="") as f:
    w = csv.writer(f)
    w.writerow(HEADER)
    for it in items:
        w.writerow([
            it["id"], it["level"], PART.get(it["id"], ""),
            it["case_ref"], it["question"], it["conclusion"],
            "\n".join(it["authority"]),
            "\n".join(f"{i+1}. {p}" for i, p in enumerate(it["key_points"])),
            "\n".join(f"{i+1}. {p}" for i, p in enumerate(it["must_not"])),
            "、".join(it["gold_articles"]),
            it["source_tier"],
        ])
print(f"wrote {len(items)} rows -> {dst}")
