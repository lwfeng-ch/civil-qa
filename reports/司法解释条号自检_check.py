# -*- coding: utf-8 -*-
"""司法解释 md 条号连续性自检（Task 8.3 临时脚本，不写入 app/，不碰 data/index）。

用法: python _check.py <file.md>
检查: 1) 条号中文数字转阿拉伯后连续无缺号无重号
      2) 无乱码指示符（\ufffd）、无 HTML 残留标签
      3) 每条非空
"""
import re
import sys

CN = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8,
      "九": 9, "十": 10, "百": 100, "零": 0}


def cn2num(s: str) -> int:
    """中文数字（一~一百零X）转整数。"""
    if s == "十":
        return 10
    if "百" in s:
        m = re.match(r"([一二三四五六七八九]?)百([一二三四五六七八九十]?)(零[一二三四五六七八九])?", s)
        h = CN[m.group(1)] * 100 if m.group(1) else 100
        rest = m.group(2) or ""
        tail = m.group(3) or ""
        v = h
        if rest:
            v += CN[rest] * (10 if rest != "十" else 10) if rest != "十" else 10
            if rest != "十":
                v = h + CN[rest] * 10 if len(rest) == 1 else h + 10 + CN[rest[1]]
        if tail:
            v += CN[tail[1]]
        return v
    if "十" in s:
        a, _, b = s.partition("十")
        return (CN[a] if a else 1) * 10 + (CN[b] if b else 0)
    return CN[s]


def check(path: str) -> int:
    text = open(path, encoding="utf-8").read()
    arts = re.findall(r"^第([一二三四五六七八九十百零]+)条", text, flags=re.M)
    nums = [cn2num(a) for a in arts]
    n = len(nums)
    problems = []
    if len(set(nums)) != n:
        dupes = sorted({x for x in nums if nums.count(x) > 1})
        problems.append(f"重复条号: {dupes}")
    expect = list(range(1, n + 1))
    if nums != expect:
        missing = sorted(set(expect) - set(nums))
        order_breaks = [(i, nums[i]) for i in range(n) if nums[i] != i + 1][:5]
        problems.append(f"缺号: {missing[:20]}; 首个乱序位置: {order_breaks}")
    if "\ufffd" in text:
        problems.append(f"乱码字符 \\ufffd x{text.count(chr(0xfffd))}")
    leftover = re.findall(r"</?[a-zA-Z][^>]*>", text)
    if leftover:
        problems.append(f"HTML 标签残留 x{len(leftover)}: {leftover[:3]}")
    empty = len(re.findall(r"第[一二三四五六七八九十百零]+条\s*$", text, flags=re.M))
    if empty:
        problems.append(f"空条文 x{empty}")
    if problems:
        print(f"FAIL {path} (n={n})")
        for p in problems:
            print("  -", p)
        return 1
    print(f"PASS {path}: 第1条..第{n}条 连续 {n} 条，无缺号重号乱码")
    return 0


if __name__ == "__main__":
    rc = 0
    for p in sys.argv[1:]:
        rc |= check(p)
    sys.exit(rc)
