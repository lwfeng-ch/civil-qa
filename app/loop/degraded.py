"""技术中断时只列可复核的已查条文，不据此推断案情或法律效果。"""

import re

from httpx import TimeoutException, TransportError

from .. import consultation
from ..verify.verdict import DISCLAIMER, Citation
from .evidence import EvidencePool

NETWORK_ERRORS = (TimeoutError, ConnectionError, TransportError)
_LIMIT = 3
_RRF_K = 60


_CIVIL_CODE_YEAR = 2021
_WILL_TIME = re.compile(r"(?:19|20)\d{2}年|(?:施行|实施|生效)[前后]")
_DEATH = re.compile(r"死亡|去世|过世|病故|离世|身故|亡故|逝世|继承开始")


def _pre_code_will(turns) -> bool:
    # 时间效力保护取立遗嘱时间。死亡或继承开始的时间不能覆盖它。
    before = None
    for turn in turns:
        correction = re.search(r"更正|说错了|改口", turn)
        for clause in re.split(r"[，,。；;！？\n]", turn):
            dates = _WILL_TIME.findall(clause)
            if not dates:
                continue
            will = re.search(r"立(?:了|下)?(?:一份)?(?:打印)?遗嘱|订立|签署|签字|立的|写的|打印遗嘱", clause)
            death = _DEATH.search(clause)
            if death:
                # 两个事件在同一短句时，按日期及事件各自的先后对应；歧义时不覆盖既有日期。
                if not will or len(dates) != 2:
                    continue
                date = dates[0 if will.start() < death.start() else 1]
            else:
                date = dates[-1]
            if before is None or (correction and will):
                before = int(date[:4]) < _CIVIL_CODE_YEAR if date.endswith("年") else date.endswith("前")
    return bool(before)


def _protected(valid, turns):
    text = "\n".join(turns)
    remedy = re.search(r"妨害|妨碍|封[住闭堵了起]|堵塞|遮挡|通风|采光|侵占", text) and re.search(
        r"怎么办|如何|怎么维权|排除|拆除|恢复|要求|请求|制止", text
    )
    transition = "打印" in text and "遗嘱" in text and (
        _pre_code_will(turns) or "时间效力" in text or "过渡期" in text
    )
    for key, art in valid.items():
        if remedy and art.law_abbr == "民法典" and "妨害物权" in art.text and "排除妨害" in art.text:
            yield key
        if transition and (
            (art.law_abbr == "民法典" and "打印遗嘱" in art.text and "见证人" in art.text)
            or (art.law_abbr == "时间效力规定" and "施行前" in art.text and "打印" in art.text and "遗嘱" in art.text)
        ):
            yield key


def _direct_topics(question, valid):
    from ..verify.consultation_facts import matches_rule
    from ..verify.legal_rules import ACTIVE, matches_source, topics_in

    # 同一主题的多个说法只占一个名额。只看当前原问，避免前轮已结束的请求挤占本轮依据。
    trial = consultation.trial_enabled()
    mentions = topics_in(question, trial=trial)
    if len(mentions) < 2:
        return []
    direct = []
    for rule in mentions:
        key = rule.source_id
        art = valid.get(key)
        if not art or art.id != key or art.status != ACTIVE:
            continue
        verified = matches_source(rule, art) if trial else matches_rule(rule.article_no, art.text)
        if verified:
            direct.append(key)
    return direct


def display_pool(pool: EvidencePool, retriever) -> EvidencePool:
    """仅约束试点受管法源。保留原池供检索诊断，降级正文与引文共用过滤结果。"""
    if not consultation.trial_enabled():
        return pool
    from ..verify.legal_rules import catalog, matches_source

    rules = {rule.source_id: rule for rule in catalog(trial=True)}
    visible = {}
    for key, item in pool.items.items():
        rule = rules.get(key)
        if rule is None or (matches_source(rule, item) and matches_source(rule, retriever.get(key))):
            visible[key] = item
    return EvidencePool(visible)


def select_evidence(rankings, valid, user_turns) -> list[str]:
    """valid 为已与请求证据池核实的 ID → Article，空轮次保留原始名次。"""
    if consultation.trial_enabled():
        from ..verify.legal_rules import catalog, matches_source

        rules = {rule.source_id: rule for rule in catalog(trial=True)}
        valid = {key: art for key, art in valid.items() if key not in rules or matches_source(rules[key], art)}
    scores: dict[str, float] = {}
    first = []
    for row in rankings:
        seen = set()
        for rank, key in enumerate(row, 1):
            if key in seen or key not in valid:
                continue
            seen.add(key)
            scores[key] = scores.get(key, 0.0) + 1 / (_RRF_K + rank)
            if rank == 1 and key not in first:
                first.append(key)
    chosen = (first + [k for k in sorted(scores, key=scores.get, reverse=True) if k not in first])[:_LIMIT]
    if user_turns:
        direct = _direct_topics(user_turns[-1], valid)
        chosen = list(dict.fromkeys(direct + chosen))[:_LIMIT]
    protected = list(_protected(valid, user_turns))
    for key in protected:
        if key in chosen:
            continue
        if len(chosen) < _LIMIT:
            chosen.append(key)
        else:
            for i in reversed(range(_LIMIT)):
                if chosen[i] not in protected:
                    chosen[i] = key
                    break
    return chosen


def enabled() -> bool:
    return consultation.enabled("evidence") or consultation.enabled("deadline")


def record(ids: list[str]) -> None:
    ctx = consultation.current()
    if ctx is not None and ctx.features.intersection({"evidence", "plan"}):
        ctx.rankings.append(ids.copy())


def transport_reason(exc: Exception) -> str:
    return "模型服务请求超时" if isinstance(exc, (TimeoutError, TimeoutException)) else "模型服务连接中断"


def delivery(gate: str, pool: EvidencePool, retriever, reason: str = "") -> tuple[str, list[Citation]]:
    from ..verify.legal_rules import ACTIVE

    pool = display_pool(pool, retriever)
    valid = {}
    for key, ev in pool.items.items():
        art = retriever.get(key)
        if (art is not None and art.id == key == ev.id and art.status == ACTIVE
                and art.law == ev.law and art.article_no == ev.article_no
                and art.text and art.text.strip() and art.text == ev.text):
            valid[key] = art
    ctx = consultation.current()
    if ctx is not None and "evidence" in ctx.features:
        ids = select_evidence(ctx.rankings, valid, ctx.user_turns)
    else:
        ids = [key for key in pool.id_list() if key in valid][:_LIMIT]
    reason = "本次请求已超时" if gate == "wall_time" or "超时" in reason else "模型服务连接中断"
    answer = reason + "，未能完成法律判断，请稍后重试。"
    citations = []
    if ids:
        answer += "\n\n以下已检索条文仅供自行核对，具体适用条件和时间效力仍需确认："
        for key in ids:
            art = valid[key]
            citations.append(Citation(key, art.law, art.article_no, art.article_no_cn, art.text[:120].replace("\n", " ")))
            answer += f"\n- {key}"
    else:
        answer += "本轮未取得可核对的条文。"
    return answer + "\n\n> " + DISCLAIMER, citations
