"""离线复算 NVIDIA 开发端点筛选。默认预览，--write 独占新建，--check 逐字节复核。"""

from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from statistics import mean

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "tests/_tmp/nim-screen-20270101"
DATA = ROOT / "data/eval/case_testset_v1.1.jsonl"
REG = ROOT / "docs/preregister/2027-01-01-NVIDIA免费端点筛选.md"
ORDER = ROOT / "docs/preregister/2027-01-01-NVIDIA问答执行顺序.md"
REPORT = ROOT / "reports/2027-01-01-NVIDIA免费模型筛选"
# 采集期间锁定，复算不加载当前配置、驱动或环境变量。
SETTINGS_SHA = "bb5312e191b5fdb6bc84338dd713d0b73e6b6bd642c1801b1f06b801caaac73a"
ORDER_SHA = "76695123578d1fd9e1dc07a08df812f872eb8bd539a48ba819c65e269e1bf7c4"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def frozen(path, expected):
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == expected, f"冻结文件不符 {path.name}")
    return raw


def read_record(path):
    raw = path.read_bytes()
    row = json.loads(raw)
    require(isinstance(row, dict) and isinstance(row["status"], str) and row["status"].isidentifier(),
            f"记录状态异常 {path.name}")
    require(type(row["seconds"]) in (int, float) and isfinite(row["seconds"]) and row["seconds"] >= 0,
            f"耗时异常 {path.name}")
    row["sha256"] = sha256(raw).hexdigest()
    return row


def usage(rows):
    calls = [c for row in rows for c in row["calls"]]
    codes = Counter("unknown" if c["http"] is None else str(c["http"]) for c in calls)
    received = [c for c in calls if c["http"] == 200]
    # 采集脚本将缺失字段也写成 0。保留可见部分，用量不全的成功响应另记。
    missing = sum(bool(c.get("usage_error")) or not c.get("input") or not c.get("output") for c in received)
    inputs = sum(c.get("input") or 0 for c in received)
    outputs = sum(c.get("output") or 0 for c in received)
    return dict(attempts=len(calls), http=dict(codes), ok=len(received), missing_usage=missing,
                input=inputs, output=outputs, tokens=inputs + outputs)


def check_calls(row, cap):
    calls = row["calls"]
    require(isinstance(calls, list) and len(calls) <= cap, "生成尝试次数异常")
    for i, c in enumerate(calls):
        require(isinstance(c, dict) and c.keys() <= {"http", "input", "output", "seconds", "valid", "tool", "usage_error"},
                "调用摘要含未登记字段")
        code = c["http"]
        require(code is None or (type(code) is int and 100 <= code <= 599), "HTTP 状态异常")
        require(code == 200 or i == len(calls) - 1, "上游失败后同一题仍有尝试")
        for field in ("input", "output"):
            n = c.get(field)
            require(n is None or (type(n) is int and n >= 0), "用量异常")
    return usage([row])


def select(probes, models):
    require([r["model"] for r in probes] == models, "初筛模型或顺序不符")
    for r in probes:
        require(r.keys() == {"model", "seconds", "passed", "status", "calls", "sha256"}, "初筛摘要字段不符")
        u = check_calls(r, 1)
        require(r["passed"] is (r["status"] == "ok"), "初筛状态与通过标志矛盾")
        if r["passed"]:
            require(u["ok"] == 1 and r["calls"][0].get("valid") is True
                    and r["calls"][0].get("tool") == "submit_plan", "初筛通过缺少有效计划")
    require(probes[0]["calls"] and probes[0]["calls"][0]["http"] == 200, "基线未确认服务可用")
    others = sorted((r for r in probes[1:] if r["passed"]), key=lambda r: (r["seconds"], r["model"]))
    return [models[0], *(r["model"] for r in others[:2])]


def score(row, model, qid, gold):
    require((row["model"], row["id"]) == (model, qid), "问答模型或题号不符")
    u = check_calls(row, 6)
    cited = set(row["citations"])
    require(row["citations"] == sorted(cited), "引用未去重排序")
    passed = row["status"] == "passed"
    require(not cited or passed, "未通过却计入引用")
    require(not passed or (u["attempts"] > 0 and u["ok"] == u["attempts"]
                           and row["checks"] and row["checks"][-1] in ("pass", "chain_partial")),
            "通过记录缺少成功响应或验收")
    hits = gold & cited
    for field, values in (("gold", gold), ("cited", cited), ("hits", hits)):
        require(type(row[field]) is int and row[field] == len(values), f"{qid} 的 {field} 与原题或引用不符")
    return dict(id=qid, status=row["status"], passed=passed, full=passed and hits == gold,
                gold=len(gold), cited=len(cited), hits=len(hits), citations=sorted(cited), matched=sorted(hits),
                recall=len(hits) / len(gold), precision=len(hits) / len(cited) if cited else 0,
                searches=row["searches"], checks=row["checks"], seconds=row["seconds"],
                calls=row["calls"], usage=u, sha256=row["sha256"])


def aggregate(model, order, rows):
    return dict(model=model, order=order, rows=rows, passed=sum(r["passed"] for r in rows),
                full=sum(r["full"] for r in rows), hits=sum(r["hits"] for r in rows),
                recall=mean(r["recall"] for r in rows) if rows else None,
                precision=mean(r["precision"] for r in rows) if rows else None, usage=usage(rows))


def rank(groups, use_tokens):
    def key(g):
        return -g["passed"], -g["full"], -g["hits"], g["usage"]["tokens"] if use_tokens else 0

    groups.sort(key=key)
    for i, g in enumerate(groups):
        g["rank"] = groups[i - 1]["rank"] if i and key(g) == key(groups[i - 1]) else i + 1


def summarize():
    settings = json.loads(frozen(WORK / "settings.json", SETTINGS_SHA))
    models, ids = settings["models"], settings["ids"]
    frozen(REG, settings["registration"])
    frozen(ORDER, ORDER_SHA)
    catalog = json.loads(frozen(WORK / "catalog.json", settings["catalog"]))
    require(set(models) <= set(catalog), "目录缺少初筛模型")
    tasks = [r for r in map(json.loads, frozen(DATA, settings["dataset"]).splitlines()) if r["id"] in ids]
    gold = {r["id"]: set(r["gold_articles"]) for r in tasks}
    require(len(tasks) == len(ids) and set(gold) == set(ids) and all(gold.values()), "开发题参考不完整")
    require(len(list(WORK.glob("probe-*.json"))) == len(models), "初筛数量不符")
    probes = [read_record(WORK / f"probe-{i}.json") for i in range(len(models))]
    selected = select(probes, models)
    selection = (WORK / "selection.json").read_bytes()
    require(json.loads(selection) == selected, "入选名单或顺序与初筛不符")
    expected = {f"qa-{i}-{qid}.json" for i in range(len(selected)) for qid in ids}
    actual = {p.name for p in WORK.glob("qa-*.json")}
    require(actual <= expected, "出现计划外问答记录")
    groups = []
    for i, model in enumerate(selected):
        order = ids[i:] + ids[:i]
        rows = []
        for qid in order:
            name = f"qa-{i}-{qid}.json"
            if name in actual:
                rows.append(score(read_record(WORK / name), model, qid, gold[qid]))
        groups.append(aggregate(model, order, rows))
    probe_usage = usage(probes)
    qa_usage = usage([row for g in groups for row in g["rows"]])
    attempts = probe_usage["attempts"] + qa_usage["attempts"]
    require(attempts <= 80, "超出登记的生成上限")
    missing = sorted(expected - actual)
    use_tokens = not missing and not qa_usage["missing_usage"]
    if not missing:
        rank(groups, use_tokens)
    return dict(settings=settings, settings_sha=SETTINGS_SHA, order_sha=ORDER_SHA,
                selection_sha=sha256(selection).hexdigest(), selected=selected, probes=probes,
                references={qid: sorted(gold[qid]) for qid in ids}, groups=groups, missing=missing,
                probe_usage=probe_usage, qa_usage=qa_usage, attempts=attempts, token_tiebreak=use_tokens)


def http(row):
    return " / ".join(str(c["http"]) if c["http"] is not None else "无状态码" for c in row["calls"]) or "无尝试"


def token_label(u):
    if not u["tokens"]:
        return "未知"
    suffix = "（部分）" if u["ok"] < u["attempts"] or u["missing_usage"] else ""
    return f"{u['tokens']}{suffix}"


def markdown(report):
    p, q = report["probe_usage"], report["qa_usage"]
    lines = ["# NVIDIA 免费开发端点筛选", "",
             f"共观测 {report['attempts']} 次生成尝试，上限 80 次。初筛 {p['attempts']} 次、{p['tokens']} token，"
             f"四题问答 {q['attempts']} 次、{q['tokens']} token。", "",
             "## 单次协议初筛", "",
             "基线固定入选，其他通过者按耗时升序取前两项，同耗时按模型名排序。中文查询条件沿用采集时判定，"
             "可复核 HTTP 状态、决策标志和工具名。", "",
             "|模型|状态|HTTP|秒|观测 token|入选|", "|---|---|---|---:|---:|---|"]
    for r in report["probes"]:
        chosen = "是" if r["model"] in report["selected"] else "否"
        lines.append(f"|{r['model']}|{r['status']}|{http(r)}|{r['seconds']:.3f}|{token_label(usage([r]))}|{chosen}|")
    lines += ["", "## 四道已见开发难题", ""]
    if report["missing"]:
        lines += ["尚缺 " + "、".join(report["missing"]) + "，仅预览已有记录，暂不排名。", ""]
    else:
        lines += ["按程序通过题数、通过且覆盖全部参考的题数、命中的题号与法条组合数依次降序。"
                  + ("前三项相同时，观测 token 较少者优先。" if report["token_tiebreak"] else
                     "问答成功响应存在用量缺失，取消用量决胜。"), "",
                  "|名次|模型|通过|通过且全覆盖|命中|宏召回|宏精确|HTTP 200 / 尝试|观测 token|",
                  "|---:|---|---:|---:|---:|---:|---:|---:|---:|"]
        refs = sum(map(len, report["references"].values()))
        for g in report["groups"]:
            u = g["usage"]
            lines.append(f"|{g['rank']}|{g['model']}|{g['passed']}/4|{g['full']}/4|{g['hits']}/{refs}|"
                         f"{g['recall']:.2%}|{g['precision']:.2%}|{u['ok']}/{u['attempts']}|{token_label(u)}|")
    lines += ["", "原计划三组题序相同，执行补记改为基线从 T92 开始，两个候选按入选顺序从 T91、T18 开始。"
              "各题新开引擎。逐题引用去重后计算召回及精确，未通过和空引用均记零，"
              "失败保留在分母中。", ""]
    for g in report["groups"]:
        lines += [f"### {g['model']}", "", "执行顺序为 " + " → ".join(g["order"]) + "。", "",
                  "|题号|状态|命中 / 参考|引用数|HTTP|观测 token|验收步骤|", "|---|---|---:|---:|---|---:|---|"]
        for r in g["rows"]:
            lines.append(f"|{r['id']}|{r['status']}|{r['hits']}/{r['gold']}|{r['cited']}|{http(r)}|"
                         f"{token_label(r['usage'])}|{' → '.join(r['checks']) or '—'}|")
        lines += [""]
    lines += ["## 口径与局限", "",
              f"- 初筛和问答中分别有 {p['http'].get('unknown', 0)}、{q['http'].get('unknown', 0)} 次无状态码。"
              "无法确认这些尝试是否送达，也不能据此判定模型不支持协议。",
              "- HTTP 200 只说明收到成功状态码，程序通过按逐题交付状态计算。"
              f"初筛和问答的成功响应中分别有 {p['missing_usage']}、{q['missing_usage']} 次用量缺失或不完整。"
              "用量按返回的输入与输出 token 相加，含未通过题，缺失部分未知，不能据此推算账单。",
              "- 每模型仅探测一次，入选模型每题仅一次试验。决策会改变检索路径，摘要不能证明检索全程未降级。"
              "未保存原始回答，程序通过和参考命中无法判定法律正确性。此小样本仅供工程选型，"
              "不能外推服务稳定性或总体表现，也不并入同题消融。", "",
              "来源为 `tests/_tmp/nim-screen-20270101/` 下的清单、目录、初筛、入选和逐题记录，"
              "参考来自 `data/eval/case_testset_v1.1.jsonl`。按 `docs/preregister/2027-01-01-NVIDIA免费端点筛选.md`"
              "及同日问答执行顺序补记复算。同名 JSON 保留逐次观测及文件指纹。", ""]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = summarize()
        md = markdown(report)
        if not (args.check or args.write):
            print(md, end="")
            return
        require(not report["missing"], "记录未齐，不生成或核验正式排名")
        files = {REPORT.with_suffix(".md"): md.encode(), REPORT.with_suffix(".json"):
                 (json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True) + "\n").encode()}
        if args.check:
            for path, content in files.items():
                require(path.read_bytes() == content, f"复算不一致 {path.name}")
            print("JSON 与 Markdown 复算一致")
        else:
            require(not any(path.exists() for path in files), "报告已存在，拒绝覆盖")
            REPORT.parent.mkdir(parents=True, exist_ok=True)
            for path, content in files.items():
                with path.open("xb") as stream:
                    stream.write(content)
                print(path)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
