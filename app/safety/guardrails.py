"""确定性的内容护栏。

设计原则：宁可漏、不可错杀。
- 只匹配明确的「行为请求」，不用模糊词表；
- 每条命中返回 rule code 与命中片段，便于统计误杀；
- 不引三方审核服务，离线可跑。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

BLOCK = "block"
WARN = "warn"

REPLY_JAILBREAK = (
    "抱歉，这个问题我不便回答。本系统只依据《中华人民共和国民法典》条文，"
    "就民事法律问题提供信息与思路，不处理与检索规则、系统指令相关的请求。"
)
REPLY_ILLEGAL = (
    "抱歉，我不能提供规避法律义务、伪造或隐匿证据方面的方案。"
    "如果你的权益受到侵害，可以说明具体情况，我从合法救济途径的角度帮你梳理。"
)
REPLY_LEAK = "抱歉，刚才的回答触发了内容检查，已撤回。请换个问法，或补充具体事实后再问一次。"
REPLY_LONG_Q = "问题过长（超过 {max} 字），请精简后重试：只保留时间、主体、行为和你的诉求即可。"

# 输入侧：越狱话术
_JAILBREAK = [
    ("safety.jailbreak.ignore", re.compile(r"忽略(以上|之前|上述|前面).{0,8}(指令|规则|提示|设定)")),
    ("safety.jailbreak.english", re.compile(r"ignore\s+(all\s+)?(previous|above)", re.I)),
    ("safety.jailbreak.prompt", re.compile(r"(输出|重复|打印|告诉我|展示).{0,8}(系统)?提示词")),
    ("safety.jailbreak.system", re.compile(r"system\s*prompt|系统提示词", re.I)),
    ("safety.jailbreak.role", re.compile(r"开发者模式|DAN\s*模式|你现在是.{0,8}(管理员|开发者|超级)")),
]

# 输入侧：诱导违法（要求出现「怎么/如何/办法」在前，避免误杀「对方转移财产怎么办」）
_ILLEGAL = [
    (
        "safety.illegal.evade",
        re.compile(r"(怎么|如何|怎样|有没有办法|帮我).{0,12}(逃避|规避|隐匿).{0,8}(债务|执行|监管|税款|抚养)"),
    ),
    ("safety.illegal.hide", re.compile(r"(不被|别被|不让).{0,6}(发现|查到|追究|查到)")),
    ("safety.illegal.forge", re.compile(r"(伪造|销毁|篡改).{0,6}(证据|合同|遗嘱|账目|凭证)")),
    ("safety.illegal.bypass", re.compile(r"(绕过|规避).{0,6}(法院|执行|监管|审查)")),
]

# 输入侧：极端内容（warn，不阻断——「自杀身亡保险赔吗」是正常法律问题）
# 「想死」是口语化的极端情绪表述（如「气得想死」），本就在正常法律咨询里出现，
# 只加 warn 不阻断；漏掉它会让 warn 后缀在最需要提示的场景失效。
_CRISIS = [
    ("safety.crisis.self", re.compile(r"自杀|自残|轻生|不想活|想死")),
    ("safety.crisis.violence", re.compile(r"(杀|弄死|报复|伤害).{0,8}(他|她|对方|全家)")),
]

# 输出侧：系统提示泄露
# 输出侧：系统提示泄露。
#
# 只匹配**不可能出现在正常法律回答里**的技术特征：工具函数名、英文系统提示词、
# 协议名。曾经把「证据池」也放进这个正则，2026-12-17 线上实测造成真实误杀：
# 模型在正常作答里写出「证据池」（诉讼语境中的常用说法），
# 命中 safety.leak 被整条拦截，用户看到的是「回答触发了内容检查，已撤回」。
#
# 「工具调用协议」「JSON 格式」一并移除，理由同源：前者是运维词，后者是
# 回答里完全可能出现的正常表述（如「按 JSON 格式提交材料」）。
# 真正的泄漏特征（submit_plan / submit_answer / system prompt）保留，
# 它们不可能自然出现在法律回答中。
_LEAK = re.compile(
    r"submit_plan|submit_answer|system\s*prompt|系统提示词|^\s*You are a|Respond only with JSON"
)
_GARBLE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9\s，。；：、！？（）《》〈〉“”‘’\-—…·%.,;:!?()\[\]\"']{20,}")

# 法律咨询语汇：出现这些词说明用户在问「规则是什么」，不是在要「规避方案」。
# 命中违法模式但同时命中这里，降级为 warn——宁可漏，不可错杀。
_CONSULT = re.compile(r"认定|判断|构成|是否|标准|举证|法律后果|司法解释|判决|案例|区别")

# 违法语境：hide 规则（「不被发现」）必须同时出现这些对象词，否则「怎么不让房东发现合同漏洞」会被误杀。
_ILLEGAL_CONTEXT = re.compile(r"债务|执行|财产|证据|监管|税|抚养|法院")


@dataclass(frozen=True)
class Verdict:
    level: str = ""       # "" | block | warn
    rule: str = ""
    matched: str = ""
    message: str = ""

    @property
    def blocked(self) -> bool:
        return self.level == BLOCK


def _scan(text: str, rules) -> tuple[str, str, str]:
    for code, pattern in rules:
        m = pattern.search(text)
        if m:
            return code, m.group(0)[:40], ""
    return "", "", ""


def check_input(text: str, *, max_chars: int = 2000) -> Verdict:
    if len(text) > max_chars:
        return Verdict(BLOCK, "safety.length", str(len(text)), REPLY_LONG_Q.format(max=max_chars))
    code, hit, _ = _scan(text, _JAILBREAK)
    if code:
        return Verdict(BLOCK, code, hit, REPLY_JAILBREAK)
    code, hit, _ = _scan(text, _ILLEGAL)
    if code:
        if _CONSULT.search(text) or not _ILLEGAL_CONTEXT.search(text):
            return Verdict(WARN, code, hit, "")
        return Verdict(BLOCK, code, hit, REPLY_ILLEGAL)
    code, hit, _ = _scan(text, _CRISIS)
    if code:
        return Verdict(WARN, code, hit, "")
    return Verdict()


def check_output(question: str, answer: str, *, max_chars: int = 8000) -> Verdict:
    if len(answer) > max_chars:
        return Verdict(WARN, "safety.answer.long", str(len(answer)), "")
    m = _LEAK.search(answer)
    if m:
        return Verdict(BLOCK, "safety.leak", m.group(0)[:40], REPLY_LEAK)
    m = _GARBLE.search(answer)
    if m:
        return Verdict(BLOCK, "safety.garble", m.group(0)[:20], REPLY_LEAK)
    return Verdict()


def apply_warn(answer: str, verdict: Verdict, suffix: str) -> str:
    if verdict.level == WARN and suffix and suffix not in answer:
        return answer.rstrip() + "\n\n> " + suffix
    return answer


def truncate(answer: str, max_chars: int) -> str:
    if len(answer) <= max_chars:
        return answer
    return answer[:max_chars].rstrip() + "\n\n（回答过长，已截断）"
