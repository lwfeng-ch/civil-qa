"""PII 脱敏：只处理有稳定格式的强标识。

姓名不做：正则无法可靠区分「张三」与「本人/相对人」，误杀会破坏法律语义。
身份证先过 mod 11-2 校验位，避免 18 位银行卡被误判为身份证。
手机号前后排除金额单位，避免「13500000000元」被当成号码。
"""
from __future__ import annotations

import re

_ID_CARD = re.compile(r"(?<![0-9])\d{17}[\dXx](?![0-9])")
_BANK_CARD = re.compile(r"(?<![0-9])\d{16,19}(?![0-9])")
_PHONE = re.compile(r"(?<![\d.万亿千百十])1[3-9]\d{9}(?![\d.万亿千百十元])")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CODES = "10X98765432"


def _valid_id_card(text: str) -> bool:
    if len(text) != 18:
        return False
    total = 0
    for i in range(17):
        ch = text[i]
        if not ch.isdigit():
            return False
        total += int(ch) * _ID_WEIGHTS[i]
    return _ID_CODES[total % 11] == text[17].upper()


def mask(text: str) -> tuple[str, list[str]]:
    """返回 (脱敏文本, 命中类型列表)。类型列表不含原值。"""
    if not text:
        return text, []
    kinds: list[str] = []
    out = text

    def apply(pattern: re.Pattern[str], label: str, validator=None) -> None:
        nonlocal out

        def repl(m: re.Match[str]) -> str:
            raw = m.group(0)
            if validator is not None and not validator(raw):
                return raw
            if label not in kinds:
                kinds.append(label)
            return f"[{label}]"

        out = pattern.sub(repl, out)

    apply(_ID_CARD, "身份证号", _valid_id_card)
    apply(_BANK_CARD, "银行卡号")
    apply(_PHONE, "手机号")
    apply(_EMAIL, "邮箱")
    return out, kinds
