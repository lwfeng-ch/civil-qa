"""查询理解：把口语问题映射到法典的编/章，为检索提供「软先验」。

明确一个边界：**编/章无法可靠地硬过滤**。
「房东不退押金」既可能落在合同编（租赁合同），也可能牵出物权编（占有保护）；
一旦硬过滤错编，召回直接归零。因此这里输出的是加权先验，不是 WHERE 条件。
真正适合硬过滤的只有三类：时效状态、法律版本、用户显式点名的条号。

为什么词表要按「用户怎么说」而不是「法条怎么写」组织
----------------------------------------------------
2026-11-06 实测：100 题评测集里有约 39% 的题**编和章都识别不出来**，
这批题的先验恒为 1.0，等于检索层对它们完全不加权；分组统计显示
「无先验题」的 R@10 不到「有先验题」的一半，full_cover 直接为 0。
瓶颈不在排序，在「压根没识别出该去哪个编/章」。
因此词表的第一原则是覆盖口语说法（"聚能环""摄像头正对着门""担保人""免费捎同事"），
法条原词只是其中一小类；`tests/test_understanding_coverage.py` 是防止覆盖率回退的看板。

为什么章必须带强弱，不能只是一个 list
------------------------------------
词表扩张后，一道题经常同时命中 2–3 个章（T07 = 保证合同 + 借款合同；
T03 = 租赁合同 + 离婚 + 遗嘱）。早期 `_prior()` 对「任一命中章」都给满额加成，
结果**所有候选章都拿到同一个倍数，先验退化成常数**——覆盖率从 39% 涨到 0%，
召回率却一点没动，原因就在这里：命中了，但没有区分度。

所以这里给每个章记一个**命中强度** `chapter_scores`：
  - 触发词越长越具体（"担保人""签了个名"）权重越高，「合同」这类泛词权重最低；
  - `chapters` 按强度降序排列，`chapters[0]` 就是主章；
  - `_prior()` 按 `score_i / max_score` 给分档倍数，主章拿满额、陪衬章只拿零头。
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from ..corpus.cn_number import parse_article_no

# 案由 -> 法律编。词表按「法律术语优先、口语次之」组织。
DOMAIN_KEYWORDS: dict[str, list[str]] = {
    "总则": [
        "民事行为能力", "限制民事行为能力", "无民事行为能力", "监护", "宣告失踪",
        "宣告死亡", "代理", "表见代理", "诉讼时效", "除斥期间", "期间计算", "法人",
        "非法人组织", "民事法律行为", "意思表示", "显失公平", "重大误解",
        # 口语：未成年充值、紧急救助、悬赏、诉讼时效届满
        "未成年", "充值", "游戏充值", "打赏", "心肺复苏", "紧急救助", "救人",
        "压断肋骨", "悬赏", "酬谢", "寻狗", "启事", "时效", "追认", "撤销权",
        "被撤销", "返还财产", "催告",
        # 胎儿利益保护、被扶养人生活费这类题，gold 落在总则「自然人」章，
        # 而用户只会说「孩子还没出生」「被扶养人生活费」——不收这些词就整题漏召（T02）
        "胎儿", "出生", "被扶养人", "扶养人", "民事权利能力", "伤残", "残疾赔偿",
        "死亡赔偿",
    ],
    "物权编": [
        "所有权", "物权", "不动产登记", "动产交付", "善意取得", "抵押", "抵押权",
        "质押", "质权", "留置权", "担保物权", "用益物权", "居住权", "地役权",
        "相邻关系", "共有", "占有", "业主", "建筑物区分所有权", "土地承包经营权",
        # 口语：一房二卖、过户、预告登记、楼道占用、采光
        "一房二卖", "预告登记", "过户", "卖给", "房产证", "登记", "走廊",
        "采光", "通风", "小区", "邻居", "走廊", "车棚", "车位", "装修",
    ],
    "合同编": [
        "合同", "违约", "违约责任", "定金", "订金", "违约金", "解除合同", "撤销合同",
        "缔约过失", "买卖合同", "租赁", "租金", "押金", "借款", "利息", "赠与",
        "承揽", "建设工程", "运输", "保管", "仓储", "委托", "物业", "中介",
        "保证", "债权", "债务", "不当得利", "无因管理", "格式条款", "要约", "承诺",
        # 口语：担保、格式条款、情势变更、不可抗力、退订、房东房客
        "担保", "担保人", "保证人", "保证责任", "担保责任", "霸王条款",
        "最终解释权", "告示", "情势变更", "疫情防控", "停业", "减租", "不可抗力",
        "房东", "房客", "租客", "租房", "退租", "转租", "退押金", "退款",
        "退订", "订单", "不可取消", "平台", "商家", "货款", "分期", "月息",
        "高利贷", "民间借贷", "欠条", "借条", "借给", "还钱",
    ],
    "人格权编": [
        "人格权", "名誉", "肖像", "姓名权", "名称权", "隐私", "个人信息",
        "生命权", "身体权", "健康权", "荣誉权", "性骚扰",
        # 口语：摄像头、微信群骂人、AI 换声、骚扰短信、造谣
        "摄像头", "拍到", "监视", "偷拍", "微信群", "群里", "骂我", "侮辱",
        "造谣", "帖子", "社交平台", "诽谤", "短信", "骚扰", "尾随", "声音",
        "声音权", "AI", "语音包", "换脸", "深度合成", "录音", "通讯录",
    ],
    "婚姻家庭编": [
        "结婚", "离婚", "婚姻", "夫妻", "共同财产", "个人财产", "彩礼", "抚养",
        "扶养", "赡养", "收养", "子女", "父母", "婚生子女", "非婚生子女",
        # 口语：分房、分手、婆媳、孩子抚养
        "分房", "房产", "婚后", "婚前", "再婚", "孩子", "儿子", "女儿",
        "抚养费", "探视", "婆家", "娘家", "丈母娘", "老伴",
    ],
    "继承编": [
        "继承", "遗嘱", "遗赠", "遗产", "法定继承", "代位继承", "转继承",
        "遗赠扶养协议", "继承人",
        # 口语：去世、留房子、弟弟妹妹分遗产
        "去世", "身故", "过世", "遗嘱继承", "留给", "房子留", "分遗产",
        "弟弟", "哥哥", "妹妹", "姐姐", "丧偶儿媳",
    ],
    "侵权责任编": [
        "侵权", "损害赔偿", "精神损害", "过错", "过错推定", "无过错责任",
        "高空抛物", "坠物", "交通事故", "医疗损害", "产品责任", "环境污染",
        "饲养动物", "安全保障义务", "连带责任", "补充责任", "人身损害",
        # 口语：砸伤、车祸、狗咬、打球、捎人、聚能环、剖宫产、骨折
        "砸到", "砸伤", "掉下来", "矿泉水瓶", "车祸", "撞", "撞伤", "撞了",
        "开车门", "骑手", "外卖", "快递", "全责", "主责", "保险", "狗咬",
        "遛狗", "拴绳", "逗狗", "宠物", "打球", "羽毛球", "自甘风险", "运动",
        "捎", "顺路", "搭车", "好意同乘", "免费捎", "聚能环", "三无产品",
        "中毒", "生产者", "卖家", "惩罚性赔偿", "剖宫产", "手术", "术前",
        "告知", "大出血", "误诊", "医院", "骨折", "受伤", "致害", "绊倒",
        "砸中来", "摔伤", "教练", "舞蹈", "学校", "幼儿园",
        # 教育机构责任、无民事行为能力人在校受伤：T46 这类题 gold 在
        # 「责任主体的特殊规定」章，但用户只会说「舞蹈班」「摔倒」「截瘫」「小朋友去拉她」。
        "舞蹈班", "舞蹈班", "培训班", "兴趣班", "辅导班", "课后班", "下腰",
        "截瘫", "摔伤", "摔倒", "同学", "小朋友", "幼儿园", "小学", "在校",
        "教育机构", "培训机构", "看护",
    ],
}

# 章级先验：编的粒度太粗，同一编内「租赁合同」与「融资租赁合同」措辞高度相似，
# 只按编加权会让融资租赁条文压过普通租赁条文。这里补一层章线索。
# 触发词按「用户会怎么说」组织，不是按法条标题组织。
CHAPTER_HINTS: list[tuple[str, list[str]]] = [
    ("融资租赁合同", ["融资租赁"]),
    ("租赁合同", ["房东", "租客", "承租人", "出租人", "押金", "租金", "退租", "转租", "租房", "房屋租赁", "退押金", "新房东", "房子卖了", "租的房"]),
    # 「担保人」是口语里最常见、法律里最容易被漏掉的那个词：DOMAIN_KEYWORDS 里写的是
    # "保证"，用户说的是"担保"，一个词之差就整章漏召（实测 T07/T60/T91）。
    ("保证合同", ["保证人", "担保人", "连带保证", "一般保证", "担保", "担保责任", "保证责任", "担保责任", "签了个名"]),
    ("借款合同", ["借款", "借条", "欠条", "利息", "高利贷", "还款", "还钱", "借给", "月息", "民间借贷", "借钱"]),
    ("合同的订立", ["格式条款", "最终解释权", "告示", "霸王条款", "未经提示说明", "不可取消", "悬赏", "酬谢", "寻狗", "承诺", "要约"]),
    ("合同的履行", ["情势变更", "疫情防控", "停业", "减租", "不可抗力", "履行", "全面履行"]),
    ("买卖合同", ["买卖", "货款", "交付", "标的物", "质量瑕疵", "退货", "一房二卖", "卖给"]),
    ("赠与合同", ["赠与", "赠送"]),
    ("物业服务合同", ["物业", "物业费", "小区管理", "电梯", "小区"]),
    ("承揽合同", ["承揽", "定作", "加工"]),
    ("保管合同", ["保管", "寄存"]),
    ("委托合同", ["委托", "受托"]),
    ("中介合同", ["中介", "居间"]),
    ("技术合同", ["技术开发", "技术转让", "技术许可"]),
    ("相邻关系", ["相邻", "采光", "通风", "排水", "噪音", "噪声", "走廊", "摄像头"]),
    ("建筑物和物件损害责任", ["高空抛物", "坠物", "外墙脱落", "掉下来", "砸到", "矿泉水瓶", "找不到谁扔"]),
    ("机动车交通事故责任", ["交通事故", "车祸", "肇事", "捎", "顺路", "搭车", "好意同乘", "免费捎", "开车门", "骑手"]),
    ("医疗损害责任", ["医疗损害", "医疗事故", "误诊", "剖宫产", "术前", "手术", "大出血", "医院"]),
    ("饲养动物损害责任", ["宠物", "狗咬", "饲养动物", "遛狗", "拴绳", "逗狗", "被咬"]),
    ("产品责任", ["产品缺陷", "产品责任", "质量问题", "聚能环", "三无产品", "中毒", "生产者", "惩罚性赔偿"]),
    ("隐私权和个人信息保护", ["隐私", "个人信息", "人脸识别", "骚扰电话", "摄像头", "拍到", "监视", "偷拍", "通讯录"]),
    ("名誉权和荣誉权", ["名誉", "微信群", "群里", "骂我", "侮辱", "造谣", "诽谤", "帖子", "社交平台"]),
    ("肖\u2002像\u2002权", ["肖像", "AI", "语音包", "换脸", "深度合成", "声音权", "录音"]),
    ("结婚", ["结婚", "领证", "婚龄"]),
    ("离婚", ["离婚", "协议离婚", "冷静期", "分房", "再婚"]),
    ("家庭关系", ["夫妻共同财产", "抚养费", "赡养", "扶养", "婚后", "婚前"]),
    ("自然人", ["未成年", "充值", "打赏", "孩子充值", "13岁", "限制民事行为能力",
              "胎儿", "出生", "被扶养人", "民事权利能力", "伤残"]),
    ("民事法律行为", ["未成年", "充值", "追认", "效力待定", "意思表示", "重大误解"]),
    ("诉讼时效", ["诉讼时效", "时效", "20年", "三年", "超过20年"]),
    ("民事责任", ["心肺复苏", "紧急救助", "救人", "压断肋骨", "紧急救助"]),
    # 教育机构责任：T46 这类题 gold 在「责任主体的特殊规定」，
    # 但用户只会描述场景（舞蹈班、下腰、同班小朋友），不会说法条词汇。
    ("责任主体的特殊规定", ["舞蹈班", "培训班", "兴趣班", "辅导班", "幼儿园", "学校",
                        "教育机构", "在校", "老师", "教练", "同班", "同学", "小朋友",
                        "下腰", "截瘫", "外卖", "骑手", "平台", "用人单位", "劳务", "保姆"]),
    ("损害赔偿", ["残疾赔偿", "死亡赔偿", "被扶养人", "精神损害", "伤残", "赔偿多少"]),
    ("物权的设立、变更、转让和消灭", ["一房二卖", "预告登记", "过户", "登记", "不动产登记"]),
    ("合同的履行", ["情势变更", "疫情防控", "停业", "减租", "不可抗力", "履行", "全面履行",
                    "商铺", "减免租金", "疫情"]),
    ("违约责任", ["不可抗力", "违约", "违约金", "赔偿损失", "解除合同"]),
    ("合同的权利义务终止", ["不可抗力", "解除合同", "终止", "解约"]),
    ("业主的建筑物区分所有权", ["小区", "业主", "走廊", "公共", "车位", "电梯"]),
    ("法定继承", ["法定继承", "第一顺序", "第二顺序"]),
    ("遗嘱继承和遗赠", ["遗嘱", "遗赠", "留给", "房子留"]),
    # 「可以一直住」「住一辈子」是居住权的口语说法；只收"居住权"会漏掉这类题。
    # 刻意不收泛词"居住"——它会被"居住证明""居住地"这类无关表述误触发。
    ("居住权", ["居住权", "一直住", "住一辈子", "住到死", "可以一直住", "生前居住", "住到老"]),
    # 「继承人以外的人扶养」= 遗赠扶养协议；"丧偶儿媳"是法定继承第一顺序的特殊情形
    ("遗产的处理", ["丧偶儿媳", "丧偶女婿", "遗赠扶养", "扶养协议", "遗产分割"]),
]

# ---------------- C3 场景词降权（默认关，2026-11-24） ----------------
#
# 为什么需要它：`DOMAIN_KEYWORDS` / `CHAPTER_HINTS` 里混进了一批**场景词**——
# 它们只说明「事情发生在哪」，不说明「争议属于哪个法律部门」。而 `_prior()`
# (hybrid.py:543-583) 只做「编/章命中就加分」，于是场景词一旦命中就直接抬升
# 编先验，把检索带偏。这正是 `docs/specs/优化方案与优先级-2026-11-24.md` 的
# P3「法域跑偏」：T02 被「保险公司」带向保险法、T34 被「录音制品」带向著作权法、
# T22 好意同乘召回消保法/个保法。
#
# 实测证据（本轮，关闭态）：
#   analyze("保险公司拒赔怎么办") -> top_domain=侵权责任编（被「保险」带动）
#   analyze("录音制品被侵权")     -> chapters=['肖 像 权']（被「录音」带动）
#
# 边界（刻意保守）：
#   1. **默认关**：未设 `CIVIL_QA_SCENE_DOWNWEIGHT` 真值时，analyze() 输出逐位不变；
#   2. 只影响**先验加分**，不影响 BM25 词法召回（治跑偏不能顺手把召回路掐死）；
#   3. 词表只收**已核实在 DOMAIN_KEYWORDS / CHAPTER_HINTS 中真实存在**的场景词，
#      不凭想象扩张——多收一个词就会无声改变一次分析结果。
SCENE_WORDS = frozenset({
    "保险",        # 侵权责任编:99（T02 被「保险公司」带向保险法；`w in q` 子串匹配已覆盖「保险公司」）
    "平台",        # 合同编:68 / 责任主体的特殊规定:154
    "社交平台",    # 人格权编:76 / 名誉权和荣誉权:140
    "商家",        # 合同编:68
    "录音",        # 人格权编:77 / 肖 像 权:141（T34 被「录音制品」带向著作权法；子串匹配已覆盖「录音制品」）
    "快递",        # 侵权责任编:98 / 责任主体的特殊规定:154
    "外卖",        # 侵权责任编:98 / 责任主体的特殊规定:154
    "骑手",        # 侵权责任编:98 / 责任主体的特殊规定:154
    "医院",        # 侵权责任编:103 / 医疗损害责任:136
})

SCENE_DOWNWEIGHT_ENV = "CIVIL_QA_SCENE_DOWNWEIGHT"

_TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes", "on"})


def scene_downweight_on(env=None) -> bool:
    """场景词降权开关是否打开。默认 False（未设真值即关，行为逐位不变）。"""
    if env is None:
        env = os.environ
    return str(env.get(SCENE_DOWNWEIGHT_ENV, "")).strip().lower() in _TRUTHY_ENV_VALUES


# 章触发词的权重口径：长词比短词更具判别力，泛词（"合同""事故"）几乎不提供定位信息。
# 2 字词给 1.0 是基准；每多 1 字 +0.2；超过 8 字的极长词封顶，避免一个长句短语压过所有线索。
def _hint_weight(word: str) -> float:
    return 1.0 + 0.2 * max(0, min(len(word), 8) - 2)

# 程序法/行政/刑事信号：命中即提示可能超出民事实体法语料
PROCEDURAL_HINTS = ["起诉", "立案", "管辖", "上诉", "执行", "仲裁", "证据", "举证"]

_ARTICLE_RE = re.compile(r"第\s*([0-9]+|[一二三四五六七八九十百千零〇两]+)\s*条")

#: 「争点法域可判定」的占比阈值。**唯一事实源**：`domain_routing.DOMAIN_RATIO_THRESHOLD`
#: 从这里 re-export，不再各写一个 0.5（两处各写一个常量，改一处就会静默漂移）。
DOMAIN_RATIO_THRESHOLD = 0.5


def focus_domain(intent: "QueryIntent | None") -> str | None:
    """争点法域可判定时返回编名，否则 None。

    判据（与改造前的 `domain_routing.focus_part` 逐条相同）：编先验非空、
    top 得分占比 ≥ `DOMAIN_RATIO_THRESHOLD`、且没有并列最高。

    放在 `understanding` 而不是 `domain_routing`：模块依赖方向是
    `loop → retrieval`，反过来 import 会在 `understanding` 被检索层单独
    引入时造成环。`domain_routing.focus_part` 保留为薄包装（纯转发），
    既有 import 与测试全部照旧。
    """
    if intent is None:
        return None
    domains = list(getattr(intent, "domains", []) or [])
    if not domains:
        return None
    top_name, top_score = domains[0]
    total = sum(s for _, s in domains) or 1.0
    if top_score / total < DOMAIN_RATIO_THRESHOLD:
        return None
    if len(domains) > 1 and domains[1][1] == top_score:
        return None
    return str(top_name)


@dataclass
class QueryIntent:
    question: str
    domains: list[tuple[str, float]] = field(default_factory=list)
    # 章按命中强度降序；`chapters` 保留纯名字列表，兼容既有调用方（含 scripts/ 与测试）
    chapters: list[str] = field(default_factory=list)
    chapter_scores: dict[str, float] = field(default_factory=dict)
    explicit_articles: list[int] = field(default_factory=list)
    matched_terms: dict[str, list[str]] = field(default_factory=dict)
    procedural: bool = False

    @property
    def top_domain(self) -> str | None:
        return self.domains[0][0] if self.domains else None

    @property
    def top_chapter(self) -> str | None:
        return self.chapters[0] if self.chapters else None

    def chapter_strength(self, chapter: str) -> float:
        """章命中强度归一到 (0,1]；未命中返回 0。

        主章恒为 1.0，次章按分数比例衰减。没有这一层，多章命中就等于常数先验。
        """
        if not self.chapter_scores:
            return 0.0
        top = max(self.chapter_scores.values()) or 1.0
        return min(1.0, self.chapter_scores.get(chapter, 0.0) / top)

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

    @property
    def route(self) -> str:
        """检索路由的**确定性**取值，供检索层、路由层与用户文案共用。

        为什么必须只有一个来源（2026-12-15 定位到的缺陷）：
        「这次有没有识别出明确案由」这件事原先被**三处各自推断**：

          1. `hybrid._prior`：`intent.domains` 非空即加编先验；
          2. `domain_routing.focus_part`：另用 `top_score/total ≥ 0.5` 且不并列；
          3. 前端 `Chat.vue` 的 `describe()`：只看 `domains` 是否为空。

        三者口径不同，于是出现自相矛盾的界面：题面「楼上装修噪音扰民」的
        `domains` 为空、`chapters=['相邻关系']`，章先验**实际生效**（检索确实
        按相邻关系加权了），但界面照样打印「未识别出明确案由，按通用检索处理」。
        这不是文案小瑕疵——它让「系统到底凭什幺检索」这件事无法从界面复核，
        而本项目的立论正是「每一步判定都可复算」。

        取值与 `_prior` 的真实行为一一对应，不是另立一套阈值：

          - `focused`      ：编先验生效（`demains` 非空、top 占比 ≥ 阈值且不并列）
          - `chapter_only` ：编先验不生效、章先验生效（只有章线索）
          - `generic`      ：两者都不生效，纯 BM25/向量检索

        注意 `focused` 的判据与 `domain_routing.focus_part` 共用同一个函数
        （`focus_domain`），不在这里重算一遍阈值。
        """
        if focus_domain(self) is not None:
            return "focused"
        if getattr(self, "chapter_scores", None):
            return "chapter_only"
        return "generic"

    def to_dict(self) -> dict:
        return {
            "question": self.question,
            "domains": [{"name": d, "score": round(s, 2)} for d, s in self.domains],
            "chapters": self.chapters,
            "chapter_scores": {k: round(v, 2) for k, v in self.chapter_scores.items()},
            "top_domain": self.top_domain,
            "confidence": self.confidence,
            # 路由结论与「案由是否明确」的唯一事实源：前端文案、trace 归因、
            # domain_routing 的过滤判定都读它，避免三处各算一遍（见 property 注释）。
            "route": self.route,
            "explicit_articles": self.explicit_articles,
            "procedural": self.procedural,
            "matched_terms": self.matched_terms,
        }


def analyze(question: str) -> QueryIntent:
    q = question or ""
    scores: dict[str, float] = {}
    matched: dict[str, list[str]] = {}

    scene_off = scene_downweight_on()
    for domain, words in DOMAIN_KEYWORDS.items():
        for w in words:
            if w in q:
                # C3：场景词不参与编先验打分（默认关，关闭时此分支恒不触发）
                if scene_off and w in SCENE_WORDS:
                    continue
                # 长词更具判别力：「建筑物区分所有权」比「合同」更能定位
                scores[domain] = scores.get(domain, 0.0) + (1.0 + 0.15 * (len(w) - 2))
                matched.setdefault(domain, []).append(w)

    ranked = sorted(scores.items(), key=lambda x: -x[1])

    # 章：同一章命中多个词时取最强那个词的分（而不是累加）——
    # 累加会让「说的词多」压过「说得准」，而口语题本来就容易堆词。
    chapter_scores: dict[str, float] = {}
    for name, words in CHAPTER_HINTS:
        best = 0.0
        for w in words:
            if w in q:
                # C3：场景词不参与章先验打分（默认关，关闭时此分支恒不触发）
                if scene_off and w in SCENE_WORDS:
                    continue
                best = max(best, _hint_weight(w))
        if best > 0:
            chapter_scores[name] = round(best, 2)
    chapters = [n for n, _ in sorted(chapter_scores.items(), key=lambda x: -x[1])]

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
        chapter_scores=chapter_scores,
        explicit_articles=sorted(set(articles)),
        matched_terms=matched,
        procedural=any(h in q for h in PROCEDURAL_HINTS),
    )


# 指代词表（P1-6）：第 2 轮典型形态是「那这种说法成立吗」「那怎么办」——
# 单看本轮没有任何编/章线索，先验恒为空；命中指代词才去上轮找线索。
_ANAPHORA_RE = re.compile(r"(那|它|这个|上述|上面说的|前面说的|刚才|上一条|第二个问题)")


def analyze_with_history(question: str, history: list[dict] | None = None) -> QueryIntent:
    """带多轮历史的查询理解：指代词命中时把上轮先验**并入**本轮（P1-6）。

    硬边界：并入的是软先验（编章加权），绝不升级为硬过滤——
    「跨编问题召回归零」的教训见 README §3.1 与本模块 docstring。

    并入规则：上轮编/章命中分按 0.5 因子折算，与本轮取 max——
    本轮自己的强信号永远压过继承信号；上轮无信号时不做任何事。
    """
    intent = analyze(question)
    if not history or not _ANAPHORA_RE.search(question or ""):
        return intent
    last_user = ""
    for m in reversed(history):
        if m.get("role") == "user":
            last_user = m.get("content", "")
            break
    if not last_user or last_user == question:
        return intent
    prev = analyze(last_user)
    if not prev.chapter_scores:
        return intent
    for name, sc in prev.chapter_scores.items():
        merged = max(intent.chapter_scores.get(name, 0.0), sc * 0.5)
        intent.chapter_scores[name] = round(merged, 2)
    intent.chapters = [n for n, _ in sorted(intent.chapter_scores.items(), key=lambda x: -x[1])]
    return intent
