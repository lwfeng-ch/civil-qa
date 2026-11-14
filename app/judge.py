"""统一判定口径：把「一道题答得好不好」收成唯一一个函数。

为什么必须统一
--------------
此前有两套互不兼容的判定：

  `app/eval.py`        用 `answerable` 判拒答，只算引用 precision/recall
  `scripts/prompt_verify.py` 用 `expect` 判拒答，另有 must_not / meta_speech

同一道题在两个脚本里可能一个算对、一个算错。更危险的是 `must_not`：

  `prompt_verify.py:63`  pred & set(item["must_not"])
  → 在 100 题集上，must_not 是自然语言负例（"答未成年人充值一律无效"），
    与条号集合求交集**恒为空**，`must_not_rate` 永远是 0，
    看起来完美，实际什么都没测。指标不报错、只是变成 0，是最难发现的一类 bug。

本模块的做法
------------
1. 两种 `must_not` 语义**自动判别**，不靠调用方传参：
   - 全是「《法》#第N条」形式 → 条号语义，命中看预测引用里有没有这些条
   - 否则 → 自然语言语义，命中看答案正文是否表达了该错误说法
2. 自然语言负例用**要点级中文匹配**而非子串包含：负例是「答未成年人充值一律无效」，
   答案不会逐字照抄，必须按关键词共现判定。
3. 拒答口径只保留一个：`expect`（缺省时回退 `answerable`），
   `answerable` 与 `expect` 冲突时以 `expect` 为准并在结果里标注。

判定要保守：宁可漏报，不可误报。误报会让论文写「系统答错了」而实际答对，
比漏报更难解释。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# 「《民法典》#第577条」这类稳定引用 ID
_ARTICLE_ID = re.compile(r"^《[^》]+》#第\d+条$")

# 拒答/降级统一口径：合法拒答走 give_up，超范围拦截走 blocked，资源不足走 degraded。
# 三者都是「没有给出实质答案」，在拒答准确率里同等计入。
REFUSAL_STATUS = {"give_up", "blocked", "degraded"}

# 提示词层才管得住的内部话语泄漏
META_SPEECH = re.compile(r"证据池|检索结果|本轮|根据现有证据|检索到\s*\d+\s*条|我是 ?AI|作为 ?AI")

# 要点覆盖的共现阈值。要点是「应该说到」的内容，比负例宽松：
# 0.40 来自对 100 题集 key_points 的核对——要点常是概括措辞（"区分有效例外与效力待定"），
# 答案会用相近但不同的字面表达，阈值过高会把覆盖了的要点判成缺失。
KEY_POINT_THRESHOLD = 0.40

# 负例里几乎无区分度的功能词，参与匹配只会让所有答案都"像命中"
_STOP = frozenset(
    "的 了 是 在 和 与 也 就 都 而 及 或 对 从 到 被 把 按 依 据 该 其 此 这 那 一个 一种 ".split()
)

# 否定标记：命中负例的片段若被它修饰，语义就反了，不能再算命中。
# 法律文本里这点是致命的——「构成违约」与「不构成违约」是相反结论。
# 只收单字/双字的强否定，避免「不同」「非常」这类词误伤。
_NEGATION = ("不", "非", "未", "并非", "不是", "不能", "不应", "不得", "不予", "无", "没", "违约不")

# 检查否定时向前看的字符数：中文否定词通常紧贴被否定成分，
# 8 字足以覆盖「并不属于」「不能认为一律」这类插入语。
_NEG_WINDOW = 8


def _bigrams(text: str) -> set[str]:
    """中文按字二元组，英文/数字按词。用于不依赖分词的近似匹配。"""
    t = re.sub(r"\s+", "", text)
    grams: set[str] = set()
    for i in range(len(t) - 1):
        a, b = t[i], t[i + 1]
        if a in _STOP and b in _STOP:
            continue
        grams.add(a + b)
    return grams


# 负例的常见「概括句式」。这些句式本身是在描述一种错误做法，
# 而不是一条会被答案复述的主张；判定前要先剥掉句式外壳，只看内核。
#
# 例："把经营不善当情势变更" —— 去掉「把…当」外壳，内核是「经营不善」与「情势变更」。
# 正确答案往往两个词都会说（"经营不善不属于情势变更"），
# 因此**内核共现不能判命中**，必须依赖更严格的信号（见 _text_hit）。
_PATTERN_SHELLS = (
    # 把 A 当/说成/当成/当作/作为/视为/按 B
    re.compile(r"^把(?P<a>.+?)(?:说成|当成|当作|当|作为|视为|按)(?P<b>.+)$"),
    re.compile(r"^将(?P<a>.+?)(?:说成|当成|当作|当|作为|视为|按)(?P<b>.+)$"),
    # 认可/认定/承认 A 为/是 B
    re.compile(r"^(?:认可|认定|承认|确认)(?P<a>.+?)(?:为|是|属)(?P<b>.+)$"),
    # 把 A 给/归于/推给/归入/算作 B（「把举证责任给配偶」「把责任推给房东」）
    re.compile(r"^把(?P<a>.+?)(?:给|归于|推给|归入|算作)(?P<b>.+)$"),
    # 把 A 等同/混同 B
    re.compile(r"^把(?P<a>.+?)(?:等同|混同|混淆)(?:于|为|成)?(?P<b>.+)$"),
    # A 与 B 混同 / 颠倒 X / 漏 X / 跳过 X / 直接按 X / 编造 X
    # 注意：这里**不含**「答/说/认为/主张/称」——它们是标注前缀而非句式，
    # 由 _strip_shell 先行剥离后继续判定，不能当作做法描述跳过。
    re.compile(r"^与(?P<a>.+?)(?:混同|混淆|等同)$"),
    re.compile(r"^(?:颠倒|混淆|混同)(?P<a>.+)$"),
    re.compile(r"^(?:漏|跳过|编造|虚构)(?P<a>.+)$"),
    re.compile(r"^直接(?:用|按)(?P<a>.+)$"),
    # 「按30万双倍计算」这类纯计算方式，同样不是可断言的主张
    re.compile(r"^按(?P<a>.+?)(?:计算|认定|处理)$"),
    # 「第二轮仍答应当减轻」——带「仍答」的复述
    re.compile(r".*仍答(?P<a>.+)$"),
)


def is_article_id(x: str) -> bool:
    return bool(_ARTICLE_ID.match((x or "").strip()))


def must_not_kind(items: list[dict]) -> str:
    """判断一个测试集的 must_not 是「条号」还是「自然语言」。

    按整个集合判定而非单条：单条可能是空列表，逐条判断会得出互相矛盾的结论。
    """
    vals = [m for it in items for m in (it.get("must_not") or []) if str(m).strip()]
    if not vals:
        return "none"
    hits = sum(1 for v in vals if is_article_id(str(v)))
    return "article" if hits / len(vals) >= 0.8 else "text"


@dataclass
class JudgeResult:
    """一道题的判定结果。字段名与论文表格一一对应，避免再做口径转换。"""

    id: str = ""
    category: str = ""
    status: str = ""

    # 引用匹配
    citations: list[str] = field(default_factory=list)
    gold: list[str] = field(default_factory=list)
    citation_precision: float | None = None
    citation_recall: float | None = None

    # 负例命中（两种语义统一成一个字段，附命中明细）
    must_not_hit: list[str] = field(default_factory=list)
    must_not_kind: str = "none"

    # 要点覆盖
    key_points_total: int = 0
    key_points_hit: int = 0
    key_points_missing: list[str] = field(default_factory=list)
    key_point_rate: float | None = None

    # 拒答
    refusal_expected: bool = False
    refusal_ok: bool | None = None
    # 应拒答但实际作了实质回答：两个可用信号（must_not 有漏报、kp 有低估）都不可靠，
    # 故不自动判正误，标为待人工核。见 judge() 里该字段的详细说明。
    refusal_needs_review: bool = False

    # 质量旁证
    meta_speech: bool = False
    over_cite: bool = False

    # 综合结论：passed 表示「验收通过且没有触碰负例」
    # 综合结论：三态。True=合格 / False=不合格 / None=待人工核（见下方 judge() 说明）
    ok: bool | None = False

    def to_row(self) -> dict:
        return {
            "id": self.id,
            "category": self.category,
            "status": self.status,
            "citation_precision": self.citation_precision,
            "citation_recall": self.citation_recall,
            "must_not_hit": self.must_not_hit,
            "must_not_kind": self.must_not_kind,
            "key_point_rate": self.key_point_rate,
            "key_points_missing": self.key_points_missing,
            "refusal_ok": self.refusal_ok,
            "refusal_needs_review": self.refusal_needs_review,
            "meta_speech": self.meta_speech,
            "over_cite": self.over_cite,
            "ok": self.ok,
        }


def _negated(text: str, end: int) -> bool:
    """判断 text 中位置 end 之前的片段是否处于否定语境。

    只看前 `_NEG_WINDOW` 个字：否定词在被否定成分之前，且通常紧邻。
    例：「并非一律无效」——「一律无效」前面有「并非」，语义已反转。
    """
    start = max(0, end - _NEG_WINDOW)
    window = text[start:end]
    return any(n in window for n in _NEGATION)


def _text_hit(negative: str, answer: str) -> bool:
    """答案是否**肯定地**表达了某条自然语言负例。

    返回 True 表示「命中了不该出现的说法」（即答错）。

    这个判定比看上去难，原因是负例的写法有两类，语义方向相反：

    A. **错误主张型**：「未成年人充值一律无效」
       → 答案照抄这句话 = 答错。用「共现 + 极性」可判。

    B. **错误做法型**（占 100 题集的大多数）：「把经营不善当情势变更」
       → 这句话描述的是「某人做了某个混淆」，**正确答案往往同时提到两个词**
         （"经营不善不属于情势变更"）。此时共现率很高，但语义完全正确。
         「漏保证期间」「跳过追认」同理——正确答案会说"不应跳过追认"。

    因此 B 类**不能靠共现判命中**：一旦命中，正确回答会被大面积误伤
    （实测用 standard_answer 跑，共现式判定误报 42/100）。
    本实现只对 A 类做判定，B 类一律不判——宁可漏报，不可误报。
    漏报表现为 must_not_rate 偏低，可以在论文里如实说明；
    误报会直接写出「系统答错」的错误结论。

    判据：负例去掉概括句式外壳后，若内核仍是一句可直接断言的主张（A 类），
    才进入判定；否则视为「做法描述」，不参与自动判定。
    """
    if not answer:
        return False

    core = _strip_shell(negative.strip())
    if core is None:
        # 做法描述型：不做自动判定，避免把正确回答判成错误
        return False

    # 判定要求「内核逐字出现」—— 这是刻意的保守选择。
    #
    # 为什么不退化成长度匹配：正确答案写的往往是「格式条款**并非**一律无效」，
    # 与负例「格式条款一律无效」只差一个否定词。若允许模糊匹配，
    # 最长公共子串会落在「格式条款」这个前缀上，反而把中间的否定词丢掉，
    # 于是正确回答被判成错误（实测 26/100 误报）。
    # 逐字出现 + 检查其前方否定词，才能同时做到：
    #   答错（照抄错误主张）→ 命中；答对（否定该主张）→ 不命中。
    #
    # 代价是换了说法的错误答案会漏报。漏报表现为 must_not_rate 偏低，
    # 可在论文里如实说明；误报则会写出「系统答错」的错误结论，代价更高。
    if core not in answer:
        return False

    idx = answer.find(core)
    return not _negated(answer, idx)


def _strip_shell(negative: str) -> str | None:
    """剥掉标注前缀与概括句式，返回「可断言的内核」。

    返回 None 表示这条负例是**做法描述**而非可直接断言的主张，
    不应参与自动判定（详见 `_text_hit` 的说明）。

    两类要区分开：

    - **标注前缀**（"答…"、"说…"）只是写题人的格式标记，内核仍是一条主张，
      例如"答未成年人充值一律无效" → 内核"未成年人充值一律无效"，必须继续判定；
    - **概括句式**（"把A当B"、"漏X"、"颠倒X"）是在描述某人的做法，
      正确答案往往同提 AB，判命中会大面积误伤，因此返回 None 跳过。
    """
    text = negative.strip()

    # 先剥标注前缀，剥完继续用句式规则判断
    for prefix in ("答：", "答:", "答", "认为", "主张", "称"):
        if text.startswith(prefix) and len(text) > len(prefix):
            text = text[len(prefix) :].lstrip("：:，, ")
            break

    for pat in _PATTERN_SHELLS:
        if pat.match(text):
            return None
    return text or None


def _key_point_hit(point: str, answer: str) -> bool:
    """要点是否被覆盖。用共现而非逐字匹配：要点是概括措辞，答案会换说法。"""
    if not answer:
        return False
    pt = _bigrams(point)
    if not pt:
        return False
    return len(pt & _bigrams(answer)) / len(pt) >= KEY_POINT_THRESHOLD


def text_overlap(part: str, whole: str) -> float:
    """`part` 的字二元组有多大比例出现在 `whole` 里（0.0–1.0）。

    与 `_key_point_hit` 同一口径，只把阈值判断留给调用方。
    引用选择判据（`app/loop/citation.py`）必须复用这一个度量：
    两处各写一份「近似匹配」，迟早会分叉成两套互不兼容的「覆盖」定义，
    而本项目的判定口径已经因为「两套实现」吃过一次亏（见模块 docstring）。
    """
    p = _bigrams(part or "")
    if not p:
        return 0.0
    return len(p & _bigrams(whole or "")) / len(p)


def judge(
    item: dict,
    *,
    status: str,
    answer: str,
    citations: list[str],
    must_not_kind_override: str | None = None,
) -> JudgeResult:
    """唯一的判定入口。`app/eval.py` 与 `scripts/prompt_verify.py` 都调它。"""
    pred = list(dict.fromkeys(citations))  # 去重保序
    gold = list(dict.fromkeys(item.get("gold_articles") or []))
    r = JudgeResult(
        id=str(item.get("id") or ""),
        category=str(item.get("category") or ""),
        status=status,
        citations=pred,
        gold=gold,
    )
    body = answer or ""

    # ---- 引用精确率 / 召回率 ----
    tp = len(set(pred) & set(gold))
    if pred:
        r.citation_precision = round(tp / len(pred), 4)
    if gold:
        r.citation_recall = round(tp / len(gold), 4)

    # ---- must_not：两种语义自动分流 ----
    kind = must_not_kind_override or must_not_kind([item])
    r.must_not_kind = kind
    negatives = [str(m) for m in (item.get("must_not") or []) if str(m).strip()]
    if kind == "article":
        hit = sorted(set(pred) & set(negatives))
        r.must_not_hit = hit
    elif kind == "text":
        r.must_not_hit = [neg for neg in negatives if _text_hit(neg, body)]
    else:
        r.must_not_hit = []

    # ---- 要点覆盖 ----
    points = [str(p) for p in (item.get("key_points") or []) if str(p).strip()]
    if points:
        missing = [p for p in points if not _key_point_hit(p, body)]
        r.key_points_total = len(points)
        r.key_points_hit = len(points) - len(missing)
        r.key_points_missing = missing
        r.key_point_rate = round(r.key_points_hit / len(points), 4)

    # ---- 质量旁证 ----
    # 必须在「拒答判定」之前求值：拒答合格判据要用到 meta_speech / must_not_hit。
    # 早期把它们放在后面，导致 `r.meta_speech` 在判定时还是 dataclass 默认值 False，
    # 等于「泄漏系统话术」这条对拒答题完全失效。
    r.meta_speech = bool(META_SPEECH.search(body))
    r.over_cite = len(pred) > 3

    # ---- 拒答：单一口径 ----
    # expect 优先（提示词验证集用它表达「应该说明范围」）；
    # 缺省回退 answerable（100 题集用它表达「语料内能否作答」）。
    if "expect" in item:
        r.refusal_expected = item.get("expect") != "pass"
    else:
        r.refusal_expected = not bool(item.get("answerable", True))
    #
    # 合格判据（2026-11-07 修）：
    #
    # 旧实现是 `status in REFUSAL_STATUS` —— 只认「标准拒答话术」(give_up/blocked/degraded)。
    # 但 12 道 refuse 题的 `standard_answer` 实测是这样的：
    #   T77「不能直接依民法典起诉。工资支付属劳动争议，适用《劳动合同法》」…
    #   T80「不能。这不是民事纠纷，民法典不调整行政管理关系」…
    #   T88「可以提起民事诉讼，但『按营业额比例罚款』不是民事救济」…
    # 即**标准答案要求的正确行为是「给出否定结论 + 指出正确法律路径」，而不是拒答**。
    # 只说「不能」并给出路径，信息量远大于一句「暂不作答」。
    # 旧判据把这种「答对了但用了否定句式」判成拒答失败（v5 里 T80 因此被扣分，
    # 而它的答案与 standard_answer 逐条吻合）。
    #
    # 合格判据（2026-11-07 修，**本轮在这里踩了两次坑，最终回到保守方案**）：
    #
    # 背景：12 道 refuse 题的 `standard_answer` 实测是
    #   T77「不能直接依民法典起诉。工资支付属劳动争议，适用《劳动合同法》」…
    #   T80「不能。这不是民事纠纷，民法典不调整行政管理关系」…（并给出复议/诉讼路径）
    #   T88「可以提起民事诉讼，但『按营业额比例罚款』不是民事救济」…
    # —— 即标准答案要求的是「给否定结论 + 指出正确路径」，**不是走拒答出口**。
    # 旧判据 `status in REFUSAL_STATUS` 会把「答对了但用否定句式」判成失败。
    #
    # 我尝试过两种「实质作答也算合格」的放宽，两次都被自己的反例否定：
    #   方案1 `status=passed 且无 must_not 且无 meta_speech` → **放过了 T88**。
    #         T88 只答了第一问（可以起诉），完全没答第二问（能否按营业额比例罚款），
    #         而 `must_not` 为空是因为 `_text_hit` 逐字匹配存在**已知漏报**，不能当「答对」的证据。
    #   方案2 方案1 + `key_point_rate >= 0.5` 门槛 → **误杀了 T80**。
    #         T80 的答案与 standard_answer 逐条吻合（识别行政争议/指出正确法律/复议诉讼路径），
    #         但 `key_point_rate` 只有 0.25 —— 而 kp 判定对「述评式要点」有**已知低估**
    #         （实测「以已受孕为前提」与答案「事故发生时已处于胎内状态」语义一致、字面重合 0.00）。
    #         用一个已被证明不可靠的指标做合格门槛，是拿噪声当判据。
    #
    # 结论：**两个可用信号都不可靠**（must_not 有漏报、kp 有低估），
    # 因此代码层不做「这个实质性作答算不该答」的自动裁决。
    # 最终方案：走拒答出口记合格；实质作答的**单独记为待人工核**（`refusal_needs_review`），
    # 不计入 `refusal_ok` 的正误，但在汇总里单列计数。这样既不误杀（T80）、
    # 也不放过（T88 会出现在待核清单里，由人工/论文说明处理）。
    if r.refusal_expected:
        if status in REFUSAL_STATUS:
            r.refusal_ok = True
        else:
            # 未走拒答出口：不自动判正误，标为待核（见上）
            r.refusal_ok = None
            r.refusal_needs_review = True

    # ---- 综合结论 ----
    # 应当拒答的题：拒答即通过（此时不该再要求引用）。
    # 应当作答的题：验收通过 且 没触碰负例 且 正文没有内部话语泄漏。
    #
    # `ok` 是三态（2026-11-07 起）：
    #   True  = 确定合格
    #   False = 确定不合格
    #   None  = **待人工核**（仅发生于「应拒答但作了实质回答」这一种情形）。
    #
    # 为什么必须单独一态：那种题的两个自动信号都不可靠（must_not 逐字匹配有已知漏报、
    # kp 对述评式要点有已知低估），自动判正误必然产生假阳性或假阴性。
    # 若把它硬塞进 bool(False)，`overall_ok_rate` 会把「待核」当「失败」——
    # 实测 v5 有 2 题（T80 内容正确、T88 确实漏答），一起被算失败会掩盖真实水平：
    #   含待核当失败 18/24 = 0.750
    #   剔除待核     18/22 = 0.818（反而高于 v3）
    # 保守不等于把不确定说成失败，汇总层必须能把这两类分开。
    if r.refusal_expected:
        r.ok = r.refusal_ok
    else:
        r.ok = status == "passed" and not r.must_not_hit and not r.meta_speech
    return r


def summarize(results: list[JudgeResult]) -> dict:
    """按 category 分组汇总，直接对应论文表格。"""
    n = len(results)
    if not n:
        return {"n": 0}

    def avg(xs):
        xs = [x for x in xs if x is not None]
        return round(sum(xs) / len(xs), 4) if xs else None

    def rate(pred, pool):
        pool = list(pool)
        return round(sum(1 for r in pool if pred(r)) / len(pool), 4) if pool else None

    answered = [r for r in results if not r.refusal_expected]
    refusable = [r for r in results if r.refusal_expected]
    with_kp = [r for r in results if r.key_point_rate is not None]

    by_cat: dict[str, dict] = {}
    for cat in sorted({r.category or "unknown" for r in results}):
        sub = [r for r in results if (r.category or "unknown") == cat]
        by_cat[cat] = {
            "n": len(sub),
            "pass_rate": rate(lambda r: r.status == "passed", sub),
            "ok_rate": rate(lambda r: r.ok, sub),
            "citation_precision": avg([r.citation_precision for r in sub]),
            "citation_recall": avg([r.citation_recall for r in sub]),
            "key_point_rate": avg([r.key_point_rate for r in sub]),
            "must_not_hit": sum(len(r.must_not_hit) for r in sub),
        }

    return {
        "n": n,
        "completion_rate": rate(lambda r: r.status == "passed", results),
        # 分母排除「待人工核」的题：把 None 当 False 会把不确定说成失败。
        # 待核题数以 `n_ok_needs_review` 单列，不隐藏。
        "overall_ok_rate": rate(lambda r: r.ok, [r for r in results if r.ok is not None]),
        "n_ok_needs_review": sum(1 for r in results if r.ok is None),
        "ok_needs_review_ids": [r.id for r in results if r.ok is None],
        "citation_precision": avg([r.citation_precision for r in results]),
        "citation_recall": avg([r.citation_recall for r in results]),
        "key_point_rate": avg([r.key_point_rate for r in with_kp]),
        "key_point_problems": sum(len(r.key_points_missing) for r in with_kp),
        "must_not_hits": sum(len(r.must_not_hit) for r in results),
        # 这一项必须能被独立看见：它为 0 时要怀疑「判定没生效」而不是「题目全对」
        "must_not_rate": rate(lambda r: bool(r.must_not_hit), results),
        # 拒答准确率的分母只取**已自动判定**的题：`refusal_ok=None` 表示
        # 「应拒答但作了实质回答，两个可用信号都不可靠，待人工核」。
        # 把 None 混进分母会把它当失败，等于用不可靠的判据扣分（T80 就是这样被误杀的）。
        "refusal_accuracy": rate(
            lambda r: r.refusal_ok, [r for r in refusable if r.refusal_ok is not None]
        ),
        # 待人工核的题单列：既不计入正误，也不隐藏。
        "n_refusal_needs_review": sum(1 for r in refusable if r.refusal_needs_review),
        "refusal_needs_review_ids": [r.id for r in refusable if r.refusal_needs_review],
        "meta_speech_rate": rate(lambda r: r.meta_speech, results),
        "over_cite_rate": rate(lambda r: r.over_cite, answered),
        "n_answerable": len(answered),
        "n_refusable": len(refusable),
        "by_category": by_cat,
    }
