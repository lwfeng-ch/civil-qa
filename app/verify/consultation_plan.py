"""只在本次消息副本分配可见依据。交卷独立检查实际引文，不要求照抄分配。"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .. import consultation
from ..config import VerifyConfig
from ..corpus.parser import Article
from ..loop.evidence import EvidencePool
from .anchor import extract_refs
from .consultation_facts import matches_rule
from .legal_rules import ACTIVE, Rule, catalog, matches_source, topics_in

_VISIBLE = re.compile(r'<evidence\s+id="([^"]+)">\s*(.*?)\s*</evidence>', re.S)
_EXCEPTION = re.compile(r"除外|但是|另有约定|不适用|例外|近亲属|异议|放弃|重大过失|施行前")
_GAP = re.compile(r"依据不足|缺少依据|尚无依据|无法确定|需补充|请确认|待核实|未覆盖|请拆|另问")
_CONCLUSION = re.compile(r"应当|必须|可以|有权|无权|不得|承担|赔偿|返还|成立|无效|视为|享有|免责|计息|计算利息")
_NARROW = "同时收窄主张与引用，每项结论保留必要依据。说明未覆盖项并引导拆问。"


def capacity(cfg: VerifyConfig) -> int:
    """数量门关闭时仍受最终展示容量限制。"""
    return max(0, min(cfg.max_refs or cfg.max_citations, cfg.max_citations))


def _system(text: str, limit: int) -> str:
    # 只替换协议模板中的引用指令，保留 dimensions 个数、工具参数及输出示例。
    text = re.sub(r"引用条数超过 6 条 → [^；\n]+|超过 5 条就删掉[^。\n]+。|删引用时[^。\n]+。", _NARROW, text)
    text = text.replace("系统硬上限是 6 条，本文要求你写到 **5 条以内**，留出余量。", f"引用上限为 {limit} 条。")
    return re.sub(r"(最多引|引用总数最多|依据段最多|最直接的|合计仍不超过|仍为最多)\s*[56] 条",
                  rf"\1 {limit} 条", text)


def _visible(messages: list[dict], pool: EvidencePool) -> dict[str, str]:
    texts = {}
    trial = consultation.trial_enabled()
    managed = {rule.source_id: rule for rule in catalog(trial=True)} if trial else {}
    for message in messages:
        content = message.get("content")
        if message.get("role") != "user" or not isinstance(content, str):
            continue
        for key, body in _VISIBLE.findall(content):
            item = pool.items.get(key)
            if not item or not body or item.id != key or not key.endswith(f"#第{item.article_no}条"):
                continue
            # 工厂补传的状态只供试点，旧规划仍以窗口和证据池正文为准。
            if trial and getattr(item, "status", "") != ACTIVE:
                continue
            if key in managed and not matches_source(managed[key], item):
                continue
            if body != item.text.strip():
                continue
            texts[key] = body
    return texts


def _topics(text: str) -> list[Rule]:
    return topics_in(text, trial=consultation.trial_enabled())


def _terms(text: str) -> set[str]:
    # 对未审校的请求只比较可见原文的词段，用于提示候选和定位完全无关的引文。
    chunks = re.split(r"[^\u4e00-\u9fff]+|如何|什么|能否|是否|可以|应当|需要|规定|法律|依据|承担|我|的", text)
    return {part[i:i + 2] for part in chunks for i in range(len(part) - 1)}


@dataclass(frozen=True)
class _Request:
    label: str
    text: str
    rule: Rule | None = None

    def candidates(self, texts: dict[str, str]) -> list[str]:
        if self.rule:
            if consultation.trial_enabled():
                return [self.rule.source_id] if self.rule.source_id in texts else []
            return [key for key, text in texts.items() if matches_rule(self.rule.article_no, text)]
        explicit = {ref.id for ref in extract_refs(self.text) if ref.id}
        if explicit:
            return [key for key in texts if key in explicit]
        wanted = _terms(self.text)
        scores = {key: len(wanted & _terms(text)) for key, text in texts.items()}
        return sorted((key for key in scores if scores[key]), key=scores.get, reverse=True)


def _requests(turns: tuple[str, ...]) -> list[_Request]:
    question = turns[-1]
    requests = []
    seen = set()
    for fragment in re.split(r"[。；;！？?\n]", question):
        rules = _topics(fragment)
        for rule in rules:
            if rule not in seen:
                requests.append(_Request(rule.purpose, fragment, rule))
                seen.add(rule)
        if rules or not fragment or not re.search(r"如何|可以|什么|是否|能否|怎么|吗|哪些|请求|主张", fragment):
            continue
        if seen and re.search(r"据此|例外|近亲属|放弃|知悉|异议", fragment):
            continue
        requests.append(_Request(f"第{len(requests) + 1}项", fragment))
    if not seen and len(turns) > 1 and re.search(r"更正|据此|还能|那|这样", question):
        for previous in reversed(turns[:-1]):
            if rules := _topics(previous):
                return [_Request(rule.purpose, question, rule) for rule in rules]
    return requests or [_Request("当前请求", question)]


def prepare_messages(messages: list[dict], question: str, pool: EvidencePool, verify_cfg: VerifyConfig) -> list[dict]:
    """裁窗之后、每次生成之前重算。仅追加指引，不向历史或正文插入引用。"""
    result = [dict(message) for message in messages]
    if not consultation.enabled("plan") or not pool:
        return result
    limit = capacity(verify_cfg)
    for msg in result:
        if msg.get("role") == "system" and isinstance(msg.get("content"), str):
            msg["content"] = _system(msg["content"], limit)
    texts = _visible(messages, pool)
    requests = _requests(consultation.user_turns(question))
    assigned: dict[str, list[str]] = {}
    gaps = []
    for request in requests:
        options = request.candidates(texts)
        if not options:
            gaps.append(request.label)
            continue
        key = options[0]
        if key not in assigned and len(assigned) >= limit:
            gaps.append(request.label)
            continue
        assigned.setdefault(key, []).append(request.label)
        if request.rule or not _EXCEPTION.search(request.text) or _EXCEPTION.search(texts[key]):
            continue
        exception = next((k for k in options if _EXCEPTION.search(texts[k])), None)
        if exception and (exception in assigned or len(assigned) < limit):
            assigned.setdefault(exception, []).append(request.label + "例外")
        else:
            gaps.append(request.label + "例外")
    lines = [f"［交卷依据分配］正文条号和标签按不同法条合计最多 {limit} 条。候选须逐项核对原文及例外，可用同等依据。"]
    lines.extend(f"{'、'.join(labels)}候选 {key}" for key, labels in assigned.items())
    if gaps:
        lines.append("未覆盖：" + "、".join(gaps) + "。" + _NARROW)
    result.append({"role": "user", "content": "\n".join(lines)})
    return result


def _units(answer: str) -> list[str]:
    # 相邻的纯引用句可给前句提供依据。独立列出的多条引文不强制分配顺序。
    units = []
    for part in re.split(r"[。！？；;\n]", answer):
        if not part.strip():
            continue
        refs = extract_refs(part)
        if units and refs and not _CONCLUSION.search(part) and not _topics(part) and not _GAP.search(part):
            if re.fullmatch(r"\s*(?:依据|根据|见|参见)?\s*(?:《[^》]+》|<ref|第).*", part):
                units[-1] += part
                continue
        units.append(part)
    return units


def lost_support(original: str, stripped: list[str]) -> bool:
    """仅拦截可定位到实质主张的依据丢失，背景引文被剥离仍由原验收处理。"""
    removed = set(stripped)
    for unit in _units(original):
        refs = extract_refs(unit)
        if refs and all(ref.raw in removed for ref in refs) and _CONCLUSION.search(unit) and not _GAP.search(unit):
            return True
    return False


def review_plan(turns: tuple[str, ...], answer: str, cited: dict[str, Article], count: int) -> str:
    """核对实际展示的引文。开放法域的词段重合只用于提示，不能证明适用或不适用。"""
    if consultation.trial_enabled():
        managed = {rule.source_id: rule for rule in catalog(trial=True)}
        cited = {key: art for key, art in cited.items() if key not in managed or matches_source(managed[key], art)}
    if len(cited) != count:
        return "实际引文缺少可核实的现行原文。" + _NARROW
    texts = {key: article.text for key, article in cited.items()}
    units = _units(answer)
    # 新规则的宽主题仅用于规划候选，实际主张及局部依据由 review_trial 逐句核对。
    requests = [r for r in _requests(turns) if r.rule and not r.rule.branches]
    asked = {request.rule for request in requests}
    for part in re.split(r"(?<=[。！？?；;\n])", answer):
        if part.rstrip().endswith(("？", "?")) or re.search(r"不(?:援引|引用)|未(?:援引|引用)", part):
            continue
        if not re.search(r"适用|减责|减轻|推定|不赔|担责|有优先购买权", part) and not _CONCLUSION.search(part):
            continue
        for rule in _topics(part):
            if not rule.branches and rule not in asked:
                requests.append(_Request(rule.purpose, part, rule))
                asked.add(rule)
    for request in requests:
        relevant = [part for part in units if request.rule in _topics(part)]
        if not relevant:
            if len(requests) > 1:
                return f"{request.label}未回应，请说明依据或明确缺口。" + _NARROW
            relevant = units
        if relevant and all(_GAP.search(part) and not _CONCLUSION.search(part) for part in relevant):
            continue
        options = request.candidates(texts)
        if not options:
            return f"{request.label}缺少对应的实际引文。" + _NARROW
        for part in relevant:
            local = {ref.id for ref in extract_refs(part) if ref.id}
            if local and _CONCLUSION.search(part) and not local.intersection(options):
                return f"{request.label}的主张与句内引文不对应。" + _NARROW
    for part in units:
        # 明示追加独立请求权时检查有无对应原文，避免由上一请求的引文自动背书。
        if re.search(r"^(?:另|此外|还)(?:可|有权|应当|能)", part):
            local = {ref.id for ref in extract_refs(part) if ref.id}
            sources = [text for key, text in texts.items() if not local or key in local]
            for remedy in (r"返还定金", r"解除.{0,6}合同", r"赔偿损失", r"继续履行"):
                if re.search(remedy, part) and not any(re.search(remedy, text) for text in sources):
                    return "追加主张缺少对应依据。" + _NARROW
    return ""
