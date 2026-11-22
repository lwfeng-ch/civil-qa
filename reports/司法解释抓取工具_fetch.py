# -*- coding: utf-8 -*-
"""court.gov.cn 司法解释页面 HTML → md 转换工具（Task 8.2 临时脚本，不入 app/）。

用法: python _fetch.py <url> <out.md>
清洗规则:
- 提取所有 <p> 段文本（司法解释正文均为 <p>）
- 去全角空格缩进、多余空白
- 首个「第X条」前的段落作为标题块（保留），之后逐条检查条号
- 输出前丢弃「相关文章」「附件」等页尾杂讯
"""
import re
import sys
import urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode("utf-8", errors="replace")


def paras(html: str) -> list[str]:
    ps = re.findall(r"<p[^>]*>(.*?)</p>", html, flags=re.S | re.I)
    out = []
    for p in ps:
        t = re.sub(r"<[^>]+>", "", p)          # 去内联标签
        t = t.replace("&nbsp;", " ").replace("&amp;", "&")
        t = t.replace("&ldquo;", "“").replace("&rdquo;", "”")
        t = t.replace("&lt;", "<").replace("&gt;", ">")
        t = re.sub(r"[\u3000\t]+", "", t)       # 全角缩进
        t = re.sub(r" +", " ", t).strip()
        if t:
            out.append(t)
    return out


def br_paras(html: str) -> list[str]:
    """备用模式：正文以 <br/> 分行（court.gov.cn 部分页面正文不在 <p> 内）。"""
    body = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", html, flags=re.S | re.I)
    body = re.sub(r"<br\s*/?>", "\n", body, flags=re.I)
    body = re.sub(r"</p>", "\n", body, flags=re.I)
    body = re.sub(r"</div>", "\n", body, flags=re.I)
    body = re.sub(r"<[^>]+>", " ", body)
    lines = []
    for t in body.split("\n"):
        t = t.replace("&nbsp;", " ").replace("&amp;", "&")
        t = t.replace("&ldquo;", "“").replace("&rdquo;", "”")
        t = t.replace("&lt;", "<").replace("&gt;", ">")
        t = re.sub(r"[\u3000\t]+", "", t)
        t = re.sub(r" +", " ", t).strip()
        if t:
            lines.append(t)
    return lines


def convert(url: str, title: str) -> tuple[str, list[str]]:
    html = fetch(url)
    ps = paras(html)
    first_art = next((i for i, t in enumerate(ps) if re.match(r"^第[一二三四五六七八九十百]+条", t)), None)
    if first_art is None or len(ps) < 30:
        # br 模式：正文可能行数少（<p> 版）或不在 <p> 中，改用全文行切分
        lines = br_paras(html)
        first_art = next((i for i, t in enumerate(lines) if re.match(r"^第[一二三四五六七八九十百]+条", t)), None)
        if first_art is not None:
            ps = lines
    # 保留：标题块（起点前最多 6 段，含文号与通过日期）+ 起点(含起首导语)之后所有
    # 连续正文段；遇到连续 3 段既非条号开头、又非「（一）」款、又非结尾署名的段落则停止
    head = ps[max(0, first_art - 6):first_art]
    head = [t for t in head if re.search(r"最高人民法院|关于|法释|（20", t)]
    body: list[str] = []
    for t in ps[first_art:]:
        t = re.sub(r"^(第[一二三四五六七八九十百零]+条)\s*(.+)$", r"\1 \2", t)
        is_art = re.match(r"^第[一二三四五六七八九十百零]+条", t)
        is_item = re.match(r"^（[一二三四五六七八九十]+）", t)
        is_tail = re.search(r"特此公告|本解释自|本规定自", t) and not is_art
        looks_noise = re.search(r"相关文章|关于我们|信息网|诉讼资产网|地址：|邮编|总机|举报电话|网站地图|版权|责任编辑|打印本页|字号|分享到|关闭|返回顶部|上一篇|下一篇|发布时间|来源：", t)
        if looks_noise:
            break
        if is_art or is_item or is_tail:
            body.append(t)
        elif body and len(t) > 12:
            # 续行段（条文跨段），保留
            body.append(t)
    # 孤立条号合并：条号行单独成段（无正文）时并入下一段
    merged: list[str] = []
    i = 0
    while i < len(body):
        t = body[i]
        if re.match(r"^第[一二三四五六七八九十百零]+条$", t) and i + 1 < len(body):
            merged.append(t + " " + body[i + 1])
            i += 2
        else:
            merged.append(t)
            i += 1
    body = merged

    md = ["# " + title, ""]
    md += head
    md.append("")
    md += body
    md.append("")
    md.append(f"> 来源：{url}")
    return "\n\n".join(md), body


if __name__ == "__main__":
    url, out, title = sys.argv[1], sys.argv[2], sys.argv[3]
    md, body = convert(url, title)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(md)
    arts = re.findall(r"^第[一二三四五六七八九十百]+条", "\n".join(body), flags=re.M)
    print(f"paragraphs={len(body)} article_heads={len(arts)}")
