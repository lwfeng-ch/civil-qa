"""本地查看规则、核验完整法源或解释有限判定，无需启动问答服务。"""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from app.corpus.parser import Article
from app.verify.legal_rules import ACTIVE, LAW, Rule, catalog, matches_source

_CORPUS = Path(__file__).resolve().parents[1] / "data" / "index" / "articles.jsonl"
_EXAMPLES = """示例
  python -m scripts.legal_rules list --json
  python -m scripts.legal_rules audit
  python -m scripts.legal_rules explain civil-1176
  python -m scripts.legal_rules explain civil-679 --turn '双方都是自然人。' --turn '我收到借款了。' --json

扩展示例
  在 TRIAL_RULES 追加一条 Rule 并填写新 ID、版本、现行全文、用途及边界。
  如 Fact('paid', '已交付', '未交付') 配 Branch('交付', ('paid',), (), '已交付', '未交付')。
  在 test_legal_rule_trial.py 对同一规则分别断言已交付、未交付、未知和冲突，并补错源用例。
  用 audit 核对原文与效力。机器核对不能替代专业法律审校。"""


def _audit(rules: tuple[Rule, ...], path: Path) -> list[dict]:
    by_id = {rule.source_id: rule for rule in rules}
    by_number = {rule.article_no: rule for rule in rules}
    problems = {}
    with path.open(encoding="utf-8") as stream:
        for line_no, line in enumerate(stream, 1):
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"第 {line_no} 行 JSON 无效") from exc
            if not isinstance(row, dict) or not isinstance(row.get("id"), str) or type(row.get("article_no")) is not int:
                raise ValueError(f"第 {line_no} 行缺少合法标识或条号")
            rule = by_id.get(row["id"])
            if rule is None and (row.get("law") == LAW or row.get("law_abbr") == "民法典"):
                rule = by_number.get(row["article_no"])
            if rule is None:
                continue
            if rule.id in problems:
                error = "重复法源"
            elif (row["id"] != rule.source_id or row["article_no"] != rule.article_no
                  or row.get("law") != rule.law or row.get("law_abbr") != "民法典"):
                error = "标识、法名或条号不符"
            elif row.get("status") != ACTIVE:
                error = "状态缺失或非现行有效"
            elif not row.get("text") or not row.get("article_no_cn") or not matches_source(rule, Article.from_dict(row)):
                error = "原文缺失或漂移"
            else:
                error = ""
            problems[rule.id] = error
    return [{"id": rule.id, "version": rule.version, "article_no": rule.article_no,
             "error": problems.get(rule.id, "法源缺失")} for rule in rules]


def _explain(rule: Rule, turns: tuple[str, ...]) -> dict:
    result = {"rule": asdict(rule), "scope": rule.scope}
    if rule.branches:
        from app.verify.legal_rule_trial import decide

        result["decisions"] = [asdict(decision) for decision in decide(rule, turns)]
    else:
        result["scope"] = f"旧专用检查仅覆盖{rule.scope}，此处只列边界。"
    return result


def _describe(rule: Rule) -> str:
    return (f"{rule.id} v{rule.version}  {rule.source_id}  {rule.review}\n"
            f"  用途 {rule.purpose}  范围 {rule.scope}\n"
            f"  条件 {'、'.join(rule.conditions)}  例外与限制 {'、'.join(rule.exceptions)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, epilog=_EXAMPLES, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="列举所有候选规则")
    audit = commands.add_parser("audit", help="逐条核对本地 JSONL 法源")
    audit.add_argument("--corpus", type=Path, default=_CORPUS, help="本地条文 JSONL，默认读取现有索引")
    explain = commands.add_parser("explain", help="按用户轮次解释一条规则")
    explain.add_argument("id", help="list 输出的规则 ID")
    explain.add_argument("--turn", action="append", default=[], help="仅传用户陈述，按发生顺序重复传入")
    for command in (listing, audit, explain):
        command.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)
    try:
        rules = catalog(trial=True)
        if args.command == "list":
            data = [asdict(rule) for rule in rules]
            human = "\n".join(map(_describe, rules))
        elif args.command == "audit":
            data = _audit(rules, args.corpus)
            human = "\n".join(f"{row['id']} v{row['version']}  第{row['article_no']}条  {row['error'] or '一致'}" for row in data)
        else:
            rule = next((r for r in rules if r.id == args.id), None)
            if rule is None:
                raise ValueError(f"未知规则 ID {args.id}")
            data = _explain(rule, tuple(args.turn))
            human = f"{_describe(rule)}\n{rule.text}\n{data['scope']}"
            for decision in data.get("decisions", ()):
                human += f"\n{decision['claim']}  {decision['state']}"
                for item in decision["evidence"]:
                    human += f"\n  第{item['turn']}轮 {item['subject']} {item['key']}={item['value']}  {item['text']}"
                for field, label in (("missing", "缺失"), ("conflicts", "冲突"), ("excluded", "排除")):
                    if decision[field]:
                        human += f"\n  {label} {'、'.join(decision[field])}"
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}) if args.json else str(exc))
        return 2
    print(json.dumps(data) if args.json else human)
    return int(args.command == "audit" and any(row["error"] for row in data))


if __name__ == "__main__":
    raise SystemExit(main())
