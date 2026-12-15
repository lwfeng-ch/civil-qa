"""中文条号与阿拉伯数字的互转。

这是 L2 条文号锚定的地基：模型可能写「第五百七十七条」，也可能写「第 577 条」，
两者必须先归一到同一个 key 才能比对。解析错误会直接导致锚定误杀或漏杀。
"""
from __future__ import annotations

import re

DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
UNITS = {"十": 10, "百": 100, "千": 1000}
CN_DIGITS = "零一二三四五六七八九"
_CN_NUM_CHARS = "".join(DIGITS) + "".join(UNITS) + "万"

# 第X条 / 第 577 条，允许中文数字与阿拉伯数字
ARTICLE_TOKEN_RE = re.compile(
    r"第\s*([0-9]+|[一二三四五六七八九十百千零〇两万]+)\s*条"
)


def cn_to_int(text: str) -> int:
    """中文数字转整数，支持到万位。无法解析时抛 ValueError。"""
    s = (text or "").strip()
    if not s:
        raise ValueError("empty numeral")
    if s.isdigit():
        return int(s)
    for ch in s:
        if ch not in _CN_NUM_CHARS:
            raise ValueError(f"非法数字字符: {ch!r} in {text!r}")

    if "万" in s:
        head, _, tail = s.partition("万")
        high = _cn_to_int_below_10000(head) if head else 1
        low = _cn_to_int_below_10000(tail) if tail else 0
        return high * 10000 + low
    return _cn_to_int_below_10000(s)


def _cn_to_int_below_10000(s: str) -> int:
    if not s:
        return 0
    total = 0
    num = 0
    for ch in s:
        if ch in DIGITS:
            num = DIGITS[ch]
        elif ch in UNITS:
            unit = UNITS[ch]
            if num == 0:
                num = 1  # 「十」读作 10，「百」读作 100
            total += num * unit
            num = 0
        else:  # pragma: no cover - 由上层校验
            raise ValueError(f"非法数字字符: {ch!r}")
    return total + num


def int_to_cn(n: int) -> str:
    """整数转中文数字（法条写法），如 1260 -> 一千二百六十。"""
    if n < 0:
        raise ValueError("negative not supported")
    if n == 0:
        return "零"
    if n < 10:
        return CN_DIGITS[n]
    if n < 20:
        return "十" + (CN_DIGITS[n % 10] if n % 10 else "")
    if n < 10000:
        s = ""
        zero_pending = False
        for unit, name in ((1000, "千"), (100, "百"), (10, "十"), (1, "")):
            d = n // unit % 10
            if d == 0:
                if s:
                    zero_pending = True
            else:
                if zero_pending:
                    s += "零"
                    zero_pending = False
                s += CN_DIGITS[d] + name
        return s
    high, low = divmod(n, 10000)
    head = int_to_cn(high) + "万"
    if low == 0:
        return head
    if low < 1000:
        return head + "零" + int_to_cn(low)
    return head + int_to_cn(low)


def parse_article_no(token: str) -> int:
    """解析「第五百七十七条」「577」「第 577 条」为整数。"""
    s = (token or "").strip()
    m = ARTICLE_TOKEN_RE.search(s)
    if m:
        s = m.group(1)
    s = s.strip()
    if not s:
        raise ValueError("empty article token")
    return cn_to_int(s)


def normalize_article_text(text: str) -> str:
    """把文本中所有「第X条」统一成「第N条」形式，便于比对。"""
    def _repl(m: re.Match) -> str:
        try:
            return f"第{cn_to_int(m.group(1))}条"
        except ValueError:
            return m.group(0)
    return ARTICLE_TOKEN_RE.sub(_repl, text)


def article_id(law_abbr: str, no: int) -> str:
    """稳定引用 ID：《民法典》#第577条。"""
    return f"《{law_abbr}》#第{no}条"

# ---------------------------------------------------------------- 数值归一（M3b）

#: 百分比形态：百分之二十 / 百分之20 / 20% / 20％（全半角）。
_PCT_RE = re.compile(
    r"百分之\s*([0-9]+(?:\.[0-9]+)?|[一二三四五六七八九十百千零〇两]+)\s*[%％]?|"
    r"([0-9]+(?:\.[0-9]+)?|[一二三四五六七八九十百千零〇两]+)\s*[%％]"
)
#: 成数形态：二成 / 三成五（三五 = 0.35）。
_CHENG_RE = re.compile(r"([一二三四五六七八九十])\s*成(?:\s*([一二三四五]))?")
#: 倍数形态：两倍 / 双倍 / 三倍。
_FOLD_RE = re.compile(r"(两|双|[一二三四五六七八九十]|[0-9]+)\s*倍")

_FOLD_MAP = {"两": 2, "双": 2, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
             "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _cn_frac_to_float(cn: str) -> float | None:
    """中文数字字符串 → float（复用 cn_to_int）。失败返回 None。"""
    try:
        return float(cn_to_int(cn))
    except ValueError:
        return None


def normalize_number(text: str) -> float | None:
    """中文数字/百分比短语 → 可比数值（影子校验的唯一数值入口）。

    覆盖形态（spec 5.3.1 规则 6）：
    - `百分之二十 / 百分之20 / 20% / 20％` → 0.2
    - `二成` → 0.2；`三成五` → 0.35
    - `两倍 / 双倍` → 2.0；`三倍` → 3.0
    - 纯中文/阿拉伯数字（如 `二十` → 20.0）复用既有 `cn_to_int`

    确定性纯函数；无法解析返回 None（调用方按 not_applicable 处理，
    **绝不猜**——数值判定宁可不评不可错评）。
    """
    s = (text or "").strip()
    if not s:
        return None

    m = _CHENG_RE.search(s)
    if m:
        base = _FOLD_MAP.get(m.group(1))
        if base is None:
            return None
        val = base / 10.0
        if m.group(2):
            val += DIGITS.get(m.group(2), 0) / 100.0
        return val

    m = _PCT_RE.search(s)
    if m:
        raw = m.group(1) or m.group(2)
        if raw is None:
            return None
        v = float(raw) if raw.replace(".", "").isdigit() else _cn_frac_to_float(raw)
        if v is None:
            return None
        return v / 100.0

    m = _FOLD_RE.search(s)
    if m:
        tok = m.group(1)
        if tok.isdigit():
            return float(tok)
        v = _FOLD_MAP.get(tok)
        return float(v) if v is not None else None

    # 纯数字（阿拉伯或中文）：百分比语境不在场时按字面值
    if s.replace(".", "", 1).isdigit():
        return float(s)
    return _cn_frac_to_float(s)
