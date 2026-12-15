# -*- coding: utf-8 -*-
"""回填渲染与补救文案：`app/loop/engine.py` 的纯函数簇。

为什么单独成模块（纯搬迁，行为逐位不变）
--------------------------------------
这些函数是「模型看到什么证据」与「打回时说什么话」的唯一事实源，都是纯函数
（不读引擎状态、只吃参数）。它们此前埋在 1600+ 行的 `engine.py` 里，与循环控制流
混在一起；改一句提示文案需要在控制流里翻找，也无法单文件复核「文案是否被顺手改动」。

搬迁纪律（本模块的存在理由，改动前必读）：
1. **一个字都不许改**。下面每个 docstring 都是决策记录——写着为什么这么做、
   踩过什么坑、哪一版假设被证伪。它们是仓库的核心资产，不是装饰。
2. 本模块**不得** `import engine`（否则循环 import）。反过来 `engine.py` 用
   `from .observation import (...)` 显式 re-export 全部名字，既有导入路径
   （`from app.loop.engine import observation_rank_first_on` 等）逐字继续可用。

运行顺序上的依赖：`no_citation_rescue_message` 末尾调用 `escalation_block`，
后者按 `LONG_COLLAPSE_CHARS` 分长短塌缩两种形态，故三者在同一模块内。
"""
from __future__ import annotations


#: `no_citation` 补救提示里最多列出多少条可引条文。
#:
#: 取 12：证据池 top_k=10，加上补检一轮的增量仍在十余条量级；列太多会撑大上下文，
#: 列太少则塌缩的答案仍可能抄不到最相关那条。超限时提示里会说明「另有 N 条未列出」。
NO_CITATION_OFFER_LIMIT = 12

#: 回填条目上限。原实现硬编码 `[:12]`，提为常量后默认仍为 12。
OBSERVATION_LIMIT = 12

#: 回填策略开关（P2-2 上下文可见性，**默认关**）。
#:
#: 为什么要有它：`_observation` 原本按 `evidence.score` 取前 12 条，那是**综合分数**，
#: 与**检索排名**不同源。名次取证（`reports/取证-引用选择vs召回-2026-11-24.md`）证明：
#: 检索排名前 6 条含 135/184 = 73.4% 的可用 gold，第 1 名命中率 60.2%；
#: 且「照抄候选前 6」在 27/88 题上优于模型实际引用（题均 cover 0.5975 vs 0.5492）。
#: 但项目纪律是「默认关、只留痕」，且关闭时历史跑批必须逐位可比，
#: 所以本改动同样默认关，由预注册 A/B 决定是否转正。
OBSERVATION_RANK_FIRST_ENV = "CIVIL_QA_OBSERVATION_RANK_FIRST"

#: 开启策略后**无条件**回填的「检索排名前 N 条」数量。
OBSERVATION_MUST_KEEP = 6

#: 回填总字符预算的 env 覆盖。未设置时取「单条上限 × 条目上限」，与改动前等价
#: （原实现是按条截断、没有总闸门）。
OBSERVATION_TOTAL_CHARS_ENV = "CIVIL_QA_OBSERVATION_TOTAL_CHARS"

_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})


def observation_rank_first_on(env=None) -> bool:
    """回填策略开关是否打开。默认 False（未设真值即关）。"""
    if env is None:
        import os
        env = os.environ
    return str(env.get(OBSERVATION_RANK_FIRST_ENV, "")).strip().lower() in _TRUTHY_VALUES


def observation_total_chars(per_item_cap: int, env=None) -> int:
    """回填总字符预算。未设 env 时退化为「单条上限 × 条目上限」，与改动前等价。"""
    if env is None:
        import os
        env = os.environ
    raw = str(env.get(OBSERVATION_TOTAL_CHARS_ENV, "")).strip()
    if raw:
        try:
            v = int(raw)
        except ValueError:
            v = 0
        if v > 0:
            return max(per_item_cap, v)
    return max(per_item_cap, per_item_cap * OBSERVATION_LIMIT)


def select_observation_items(
    results: list[dict],
    *,
    must_keep: int = OBSERVATION_MUST_KEEP,
    limit: int = OBSERVATION_LIMIT,
) -> list[dict]:
    """挑出本轮回填条目：检索排名前 `must_keep` 条必进，其余按分数补到 `limit`。

    纯函数（不读 env、不碰状态），便于单测直接验证「排名优先」语义。
    依据见 `OBSERVATION_RANK_FIRST_ENV` 注释：按 score 排序会与检索排名错位，
    而 gold 恰恰高度富集在排名最前面。
    """
    if not results:
        return []
    head = list(results[: max(0, must_keep)])
    head_ids = {r["id"] for r in head}
    rest = [r for r in results if r["id"] not in head_ids]
    rest.sort(key=lambda x: -x["evidence"].score)
    return head + rest[: max(0, limit - len(head))]


def render_observation_blocks(
    items: list[dict],
    *,
    per_item_cap: int,
    total_cap: int,
) -> tuple[list[str], list[str], list[str]]:
    """渲染 `<evidence>` 块，返回 (块列表, 实际回填 id, 因总预算被丢弃 id)。

    两处**必须**保持的语义：
    1. 单条超过 `per_item_cap` 时截尾并加「……（已截尾）」，与改动前逐字一致；
    2. **永远至少回填 1 条**——空 observation 会让模型以为本轮什么都没检索到。
    """
    blocks: list[str] = []
    kept: list[str] = []
    dropped: list[str] = []
    used = 0
    for r in items:
        text = r["text"]
        if len(text) > per_item_cap:
            text = text[:per_item_cap] + "\n……（已截尾）"
        block = f'<evidence id="{r["id"]}">\n{text}\n</evidence>'
        if kept and used + len(block) > total_cap:
            dropped.extend(x["id"] for x in items[len(kept):])
            break
        blocks.append(block)
        kept.append(r["id"])
        used += len(block)
    return blocks, kept, dropped


#: 判定「长塌缩」的字符阈值：100 字以上的零引用答案按「已论证但无条号」处置。
#:
#: 实测依据（2026-11-16，取轨迹里真实 `submit_answer` 正文，零配额）：
#:   长塌缩 A14/T09：四轮 226 / 232 / 295 / 315 字，`extract_refs()` 全 0，
#:       连「第」字都不出现，但「结论/依据/适用分析/责任后果/例外与限制」结构齐全；
#:   短塌缩 A14b/T05、T06：29–40 字且四轮逐字相同。
#: 两种形态缺的东西不同：长的缺「逐条挂证据池条号」，短的缺骨架与展开。
LONG_COLLAPSE_CHARS = 100


def escalation_block(
    attempt: int = 1,
    prev_chars: int | None = None,
    evidence: int | None = None,
) -> str:
    """第 2 次及以后因「零引用」打回时的**升级提示**；第 1 次返回空串。

    为什么需要（2026-11-16 机制取证，脚本 `reports/_tmp/a13_collapse.py`，零配额）：
    上一轮我给补救提示加上了「可引条文清单」，但轨迹显示塌缩那几轮的事件是
    `no_citation_rescue(attempt=1..4, evidence=28–31, offered=12)` —— **证据池非空、
    清单确实发出去了**，模型仍连续四轮交 `refs:0` 的答案（T05 / T09 均是此形态）。
    故「旧提示不列可抄目标，所以抄不到」这一假设被证伪：真正的形态是「给了也不改」。

    于是改成按 attempt 升级：第 2 次起点明可核对的事实（上一轮正文只有 N 字符、
    证据池已有 M 条），并给出三条可执行硬指令。第 1 次不升级，保证与旧行为逐位相同，
    避免把「首次打回」也变成一次额外说教。

    仍然只补可执行性、不放松校验：补上的引用照样要过存在性、悬空、三层核验；
    `refs:N` 仍是信息项；`max_refs` 仍按不同法条计数。
    """
    if attempt < 2:
        return ""
    facts: list[str] = []
    if prev_chars is not None:
        facts.append(f"上一轮正文 {prev_chars} 字符")
    if evidence is not None:
        facts.append(f"本轮证据池已有 {evidence} 条条文")
    head = f"［升级提示］这是第 {attempt} 次因「零引用」被打回"
    if facts:
        head += "：" + "、".join(facts)
    # 诊断必须按实测分型（2026-11-16，`reports/_tmp/collapse_by_tokens.py`，按
    # (题面, tokens) 双条件配对，零模型配额）：
    #   A14 的 T09 prev_chars = 226 / 232 / 295 / 315 → 论证已经写出来，缺的是条号；
    #   A14b 的 T05/T06/T09 prev_chars = 29 / 34 / 40 → 确实被压缩成了结论句。
    # 两种形态同时存在，用同一句「写了多少字」会打偏：上一版一律要求「不少于 200 字」，
    # 对 226 字那种形态等于告诉模型「已经达标」，它自然不会去补 <ref/>。这正是
    # A14/A14b 塌缩未减少、token 反涨 25%（T09 跑到 7 轮 36k token）的成因。
    long_form = prev_chars is not None and prev_chars >= LONG_COLLAPSE_CHARS
    if long_form:
        # 226 / 232 / 295 / 315 字这一档：论证已写出来，缺的是条号。
        # **不能**再说「不少于 200 字」—— 那等于告诉模型「已达标」，它自然不会补 <ref/>。
        diag = (
            "**先看长度**：这个字数说明论证已经写出来了，所以「写得短」不是问题；"
            "被打回的原因是正文里**一个 <ref/> 都没有**。\n"
            "**不得原样重交**，但**也不要重写论证** —— 本轮只做插入，按下面三步执行：\n"
            "1. 找出正文里每条含「应当 / 可以 / 有权 / 承担 / 属于 / 不得 / 无效」的论断句；\n"
            "2. 在该句末尾插入一个来自下方清单的 <ref id=\"…\"/>（一句配一条，"
            "写法直接照抄清单，不要自创条号）；\n"
            "3. 结论、依据、适用分析、责任后果、例外与限制**一个字都不要删**。\n"
        )
    else:
        # 29 / 34 / 40 字这一档：确实被压成了结论句，既要展开也要补引用。
        # 长度下限有实测依据：通过的答案在 300 字以上，20–40 字的全部被打回。
        diag = (
            "**先看长度**：这个字数说明答案被压缩成了结论句；被打回的原因既有「太短」，"
            "也有**一个 <ref/> 都没有**。**不得原样重交**，本轮按下面四步执行：\n"
            "1. 先按骨架补全：结论 → 依据 → 适用分析 → 责任后果 → 例外与限制，"
            "正文不少于 200 字（实测通过的答案都在 300 字以上，20–40 字的全部被打回）；\n"
            "2. 再**只做插入**：找出每条含「应当 / 可以 / 有权 / 承担 / 属于 / 不得 / 无效」"
            "的论断句；\n"
            "3. 在该句末尾插入一个来自下方清单的 <ref id=\"…\"/>，写法照抄清单，"
            "不要自创条号；\n"
            "4. 若证据仍不足，可先执行一次检索（submit_plan 或 search_knowledge）补证，"
            "但检索不是替换论证的理由。\n"
        )
    return head + (
        "。\n"
        + diag
        + "若某句论断确实找不到清单里能支撑它的条文，请把那句改写成「依据现有证据无法确定」，"
        "而不是留着无依据的论断。\n"
    )


def no_citation_rescue_message(
    available_ids,
    limit: int = NO_CITATION_OFFER_LIMIT,
    attempt: int = 1,
    prev_chars: int | None = None,
    evidence: int | None = None,
) -> str:
    """构造 `no_citation` 打回的补救提示，**并列给出可引条文的 id**。

    为什么要列清单（2026-11-16 实测取证，不是推测）：

    从 `logs/eval/traces.eval.jsonl` 取回 A12 里 4 道 `no_citation` 失败题的真实答案，
    用 `extract_refs()` 直接数引用：
      - T04 失败轮是「可以要求返还」**6 字符**，四轮逐字相同、0 引用，`第`/`条` 均不出现；
      - T06 29 字符、T08 48–54 字符，同样 0 引用；
      - 同题**通过**的轮次是 329 / 312 / 393 字符、4 / 2 / 5 条引用。
    即这不是「抽取器认不出写法」（答案里根本没有条号文本），而是**输出塌缩**。
    旧提示只说「只能引用本轮证据池中已出现的条文」，却不列池里有什么 —— 已塌缩成
    一句话的模型拿不到可抄的目标，于是反复交同一句话直到 `retry_exhausted`
    （A12b/A12c 里这 4 题又各自恢复，进一步说明这是随机塌缩而非能力问题）。

    本函数只补「可执行性」，不放松任何校验：补上的引用仍要过存在性、悬空、三层核验；
    `refs:N` 仍是信息项；`max_refs` 仍按不同法条计数。
    """
    ids = [str(a) for a in (available_ids or ()) if str(a).strip()]
    if ids:
        block = (
            "本轮证据池中**可直接引用**的条文（照抄下面任一 id 即可，不要编造新条号）：\n"
            + "\n".join(f'- <ref id="{a}"/>' for a in ids[:limit])
            + "\n"
        )
        if len(ids) > limit:
            block += f"（另有 {len(ids) - limit} 条未列出；确需使用时请先检索确认。）\n"
    else:
        block = (
            "本轮证据池为空：请先执行检索（submit_plan 或 search_knowledge），"
            "不要凭空标注条号。\n"
        )
    return (
        "［系统提示］你提交的答案没有任何可核验的法条引用，因此无法通过验收。\n"
        "**必须做两件事，缺一不可**：\n"
        "1. **保留完整论证**——结论、依据、适用条件、待确认事实都不能删。"
        "不要把答案缩短成一句结论，那会被再次打回。\n"
        "2. **为每条规范性论断补上引用**：<ref id=\"《民法典》#第N条\"/>，"
        "只能引用本轮证据池中已出现的条文。\n"
        + block
        + "若证据确实不足，请在答案中说明已检索范围并声明无法回答。"
        + escalation_block(attempt, prev_chars, evidence)
    )
