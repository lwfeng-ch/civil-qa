"""查询理解：把口语问题映射到法典的编/章，为检索提供「软先验」。

明确一个边界：**编/章无法可靠地硬过滤**。
「房东不退押金」既可能落在合同编（租赁合同），也可能牵出物权编（占有保护）；
一旦硬过滤错编，召回直接归零。因此这里输出的是加权先验，不是 WHERE 条件。
真正适合硬过滤的只有三类：时效状态、法律版本、用户显式点名的条号。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..corpus.cn_number import parse_article_no

# 案由 -> 法律编。词表按「法律术语优先、口语次之」组织。
DOMAIN_KEYWORDS: dict[str, list[str]] = {
    "总则": [
        "民事行为能力", "限制民事行为能力", "无民事行为能力", "监护", "宣告失踪",
        "宣告死亡", "代理", "表见代理", "诉讼时效", "除斥期间", "期间计算", "法人",
        "非法人组织", "民事法律行为", "意思表示", "显失公平", "重大误解",
    ],
    "物权编": [
        "所有权", "物权", "不动产登记", "动产交付", "善意取得", "抵押", "抵押权",
        "质押", "质权", "留置权", "担保物权", "用益物权", "居住权", "地役权",
        "相邻关系", "共有", "占有", "业主", "建筑物区分所有权", "土地承包经营权",
    ],
    "合同编": [
        "合同", "违约", "违约责任", "定金", "订金", "违约金", "解除合同", "撤销合同",
        "缔约过失", "买卖合同", "租赁", "租金", "押金", "借款", "利息", "赠与",
        "承揽", "建设工程", "运输", "保管", "仓储", "委托", "物业", "中介",
        "保证", "债权", "债务", "不当得利", "无因管理", "格式条款", "要约", "承诺",
    ],
    "人格权编": [
        "人格权", "名誉", "肖像", "姓名权", "名称权", "隐私", "个人信息",
        "生命权", "身体权", "健康权", "荣誉权", "性骚扰",
    ],
    "婚姻家庭编": [
        "结婚", "离婚", "婚姻", "夫妻", "共同财产", "个人财产", "彩礼", "抚养",
        "扶养", "赡养", "收养", "子女", "父母", "婚生子女", "非婚生子女",
    ],
    "继承编": [
        "继承", "遗嘱", "遗赠", "遗产", "法定继承", "代位继承", "转继承",
        "遗赠扶养协议", "继承人",
    ],
    "侵权责任编": [
        "侵权", "损害赔偿", "精神损害", "过错", "过错推定", "无过错责任",
        "高空抛物", "坠物", "交通事故", "医疗损害", "产品责任", "环境污染",
        "饲养动物", "安全保障义务", "连带责任", "补充责任", "人身损害",
    ],
}

# 章级先验：编的粒度太粗，同一编内「租赁合同」与「融资租赁合同」措辞高度相似，
# 只按编加权会让融资租赁条文压过普通租赁条文。这里补一层章线索。
CHAPTER_HINTS: list[tuple[str, list[str]]] = [
    ("融资租赁合同", ["融资租赁"]),
    ("租赁合同", ["房东", "租客", "承租人", "出租人", "押金", "租金", "退租", "转租", "租房", "房屋租赁"]),
    ("借款合同", ["借款", "借条", "欠条", "利息", "高利贷", "还款", "还钱"]),
    ("买卖合同", ["买卖", "货款", "交付", "标的物", "质量瑕疵", "退货"]),
    ("赠与合同", ["赠与", "赠送"]),
    ("保证合同", ["保证人", "连带保证", "一般保证"]),
    ("物业服务合同", ["物业", "物业费", "小区管理"]),
    ("承揽合同", ["承揽", "定作", "加工"]),
    ("保管合同", ["保管", "寄存"]),
    ("委托合同", ["委托", "受托"]),
    ("中介合同", ["中介", "居间"]),
    ("技术合同", ["技术开发", "技术转让", "技术许可"]),
    ("相邻关系", ["相邻", "采光", "通风", "排水", "噪音", "噪声"]),
    ("建筑物和物件损害责任", ["高空抛物", "坠物", "外墙脱落"]),
    ("机动车交通事故责任", ["交通事故", "车祸", "肇事"]),
    ("医疗损害责任", ["医疗损害", "医疗事故", "误诊"]),
    ("饲养动物损害责任", ["宠物", "狗咬", "饲养动物"]),
    ("产品责任", ["产品缺陷", "产品责任", "质量问题"]),
    ("隐私权和个人信息保护", ["隐私", "个人信息", "人脸识别", "骚扰电话"]),
    ("结婚", ["结婚", "领证", "婚龄"]),
    ("离婚", ["离婚", "协议离婚", "冷静期"]),
    ("家庭关系", ["夫妻共同财产", "抚养费", "赡养", "扶养"]),
    ("法定继承", ["法定继承", "第一顺序", "第二顺序"]),
    ("遗嘱继承和遗赠", ["遗嘱", "遗赠"]),
]

# 程序法/行政/刑事信号：命中即提示可能超出民事实体法语料
PROCEDURAL_HINTS = ["起诉", "立案", "管辖", "上诉", "执行", "仲裁", "证据", "举证"]

_ARTICLE_RE = re.compile(r"第\s*([0-9]+|[一二三四五六七八九十百千零〇两]+)\s*条")


@dataclass
class QueryIntent:
    question: str
    domains: list[tuple[str, float]] = field(default_factory=list)
    chapters: list[str] = field(default_factory=list)
    explicit_articles: list[int] = field(default_factory=list)
    matched_terms: dict[str, list[str]] = field(default_factory=dict)
    procedural: bool = False

    @property
    def top_domain(self) -> str | None:
        return self.domains[0][0] if self.domains else None

    @property
    def confidence(self) -> float:
        """先验强度：命中词数与分布集中度的综合，用于决定加权力度。"""
        if not self.domains:
            return 0.0
        top_score = self.domains[0][1]
        total = sum(s for _, s in self.domains) or 1.0
        hits = len(self.matched_terms.get(self.domains[0][0], []))
        concentration = top_score / total
        volume = min(1.0, hits / 3.0)
        return round(concentration * (0.5 + 0.5 * volume), 3)

    def to_dict(self) -> dict:
        return {
            "question": self.question,
            "domains": [{"name": d, "score": round(s, 2)} for d, s in self.domains],
            "chapters": self.chapters,
            "top_domain": self.top_domain,
            "confidence": self.confidence,
            "explicit_articles": self.explicit_articles,
            "procedural": self.procedural,
            "matched_terms": self.matched_terms,
        }


def analyze(question: str) -> QueryIntent:
    q = question or ""
    scores: dict[str, float] = {}
    matched: dict[str, list[str]] = {}

    for domain, words in DOMAIN_KEYWORDS.items():
        for w in words:
            if w in q:
                # 长词更具判别力：「建筑物区分所有权」比「合同」更能定位
                scores[domain] = scores.get(domain, 0.0) + (1.0 + 0.15 * (len(w) - 2))
                matched.setdefault(domain, []).append(w)

    ranked = sorted(scores.items(), key=lambda x: -x[1])

    chapters: list[str] = []
    for name, words in CHAPTER_HINTS:
        if any(w in q for w in words):
            chapters.append(name)

    articles: list[int] = []
    for m in _ARTICLE_RE.finditer(q):
        try:
            articles.append(parse_article_no(m.group(1)))
        except ValueError:
            continue

    return QueryIntent(
        question=q,
        domains=ranked,
        chapters=chapters,
        explicit_articles=sorted(set(articles)),
        matched_terms=matched,
        procedural=any(h in q for h in PROCEDURAL_HINTS),
    )
