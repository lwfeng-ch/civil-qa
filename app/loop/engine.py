"""受控智能体循环：门控 -> 决策 -> 工具执行 -> 观察回填 -> 验收。

模型只保留「规划检索」与「提交答案」两项权力；停机、合格判定、引用可信度
全部由本模块与 verify 层以确定性代码执行。
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..config import Config
from ..observe.context import trace as observe_trace
from ..retrieval.hybrid import Retriever
from ..retrieval.understanding import analyze_with_history
from ..verify import subject as subject_check
from ..verify.verdict import DISCLAIMER, Citation, Verifier, VerdictResult, is_smalltalk, out_of_scope
from . import collapse_rescue, discipline, refbudget, refusal, repair
from .driver import Driver, Runtime, build_driver, estimate_tokens
from .evidence import Evidence, EvidencePool
from .gates import GateEvaluator, LoopState
from .protocol import assistant_message, build_system_prompt, protocol_error_message
from .trace import Tracer, trace_path_for

_ARTICLE_MENTION = re.compile(r"第\s*(?:\d+|[一二三四五六七八九十百千零〇两]+)\s*条")

#: 「重试交回逐字相同答案」时，可以判定为**已无任何可执行修复方向**的 check 集合。
#:
#: 为什么必须显式列出、而不是把「不在集合里的一律算具体原因」：这个集合定义了
#: 「哪类打回还值得再试一次」。写错一项的代价不是多跑一轮，而是把**可修缺陷提前判死**。
#:
#: `no_citation` 故意不在集合内（2026-11-15 R-11 取证，A7 臂实测）：
#: 它是唯一带专用补救动作的 check —— `no_citation_rescue` 会要求保留完整论证、
#: 为每条规范性论断补 <ref/>、必要时允许再检索一次。把它当泛化原因时，
#: 提前收口会在补救分支之前 return，补救提示永远发不出去。
#: A7 臂 T04/T06/T08/T49/T64 五题正是这条路径：无引用打回 → 模型逐字重交同一答案
#: → 判死并把答案覆盖成 113 字符的 give_up 模板（`repeated_answer`）。
REPEAT_UNRECOVERABLE_CHECKS = frozenset({"empty_answer", "no_answer_claim"})

#: `no_citation` 补救提示里最多列出多少条可引条文。
#:
#: 取 12：证据池 top_k=10，加上补检一轮的增量仍在十余条量级；列太多会撑大上下文，
#: 列太少则塌缩的答案仍可能抄不到最相关那条。超限时提示里会说明「另有 N 条未列出」。
NO_CITATION_OFFER_LIMIT = 12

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


def repeat_is_unrecoverable(checks) -> bool:
    """重试时交回逐字相同的答案，是否已无任何可执行的修复方向。

    只为 True 的情形是「只有泛化原因」：空答案 / 未检索即声称无答案。
    - `refs:N` 是引用数量信息项、不是拒绝原因，一律忽略；
    - 任何带具体原因的 check（dangling / number_anchor / repealed / no_citation …）
      都返回 False —— 它们要么说明了「哪里不合格」，要么配有专用补救动作，
      继续重试比换一句模板更有价值。

    纯函数，不含状态：判据只有一个事实源，守卫可直接单测（见
    tests/test_loop_repeat_guard.py）。
    """
    for c in checks or ():
        c = str(c)
        if c.startswith("refs:"):
            continue
        if c not in REPEAT_UNRECOVERABLE_CHECKS:
            return False
    return True

#: 分级拒答的 reason code 需要落日志（不是只进 json）：带题号与等级，便于按等级聚合。
logger = logging.getLogger(__name__)

SCOPE_GUIDANCE = {    "刑事法律问题": "本系统面向民事法律咨询，刑事案件涉及侦查、批捕、量刑等程序，不适合由本系统给出判断。建议立即咨询执业律师或拨打当地法律援助热线。",
    "法律文书代写": "本系统不提供法律文书代写服务，仅能就相关民事法律条文作检索与说明。建议由执业律师根据具体案情起草。",
    "诉讼策略与结果预测": "诉讼策略与裁判结果受证据、管辖、法官裁量等多重因素影响，本系统不对此作预测。建议携带材料咨询执业律师。",
}


@dataclass
class RunResult:
    status: str
    answer: str
    citations: list[Citation] = field(default_factory=list)
    rounds: int = 0
    tokens: int = 0
    elapsed_s: float = 0.0
    gate: str = ""
    gate_reason: str = ""
    attempts: int = 0
    evidence_ids: list[str] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)
    trace_path: str = ""
    session_id: str = ""
    trace_id: str = ""
    # ---- 以下五项只在对应开关打开时才有值（默认空 ⇒ to_dict 逐位等于改动前） ----
    #: 作答前拆解（answer_type / required_points / facts / unknown_facts），见 discipline。
    answer_frame: dict = field(default_factory=dict)
    #: Question Coverage 结果（covered / partially_covered / uncovered + 每点分数）。
    coverage: dict = field(default_factory=dict)
    #: 引用数量裁剪记录（before / after / deduped / dropped），见 refbudget。
    ref_trim: dict = field(default_factory=dict)
    #: 分级拒答：答案等级与机器可读 reason code，见 refusal。
    answer_class: str = ""
    reason_code: str = ""

    def to_dict(self) -> dict:
        out = {
            "status": self.status,
            "answer": self.answer,
            "citations": [c.to_dict() for c in self.citations],
            "rounds": self.rounds,
            "tokens": self.tokens,
            "elapsed_s": round(self.elapsed_s, 3),
            "gate": self.gate,
            "gate_reason": self.gate_reason,
            "attempts": self.attempts,
            "evidence_ids": self.evidence_ids,
            "checks": self.checks,
            "trace_path": self.trace_path,
            "session_id": self.session_id,
            "trace_id": self.trace_id,
        }
        # 新增字段**只在有值时出现**：开关全关时本方法与改动前逐位相同，
        # 历史 json 的键集合不会被动改变（守卫 test_loop_refusal.py 钉住这一条）。
        if self.answer_frame:
            out["answer_frame"] = self.answer_frame
        if self.coverage:
            out["coverage"] = self.coverage
        if self.ref_trim:
            out["ref_trim"] = self.ref_trim
        if self.answer_class:
            out["answer_class"] = self.answer_class
        if self.reason_code:
            out["reason_code"] = self.reason_code
        return out


def _fingerprint(query: str, ids: list[str]) -> str:
    """动作指纹：查询归一 + 结果集签名。

    只比对查询串会漏判——模型换个同义词，字符串不同但检索结果完全一致。
    叠加结果集签名后，「等价动作」才判得准。
    """
    norm = "".join(ch for ch in query if ch.isalnum())
    sig = hashlib.md5(("|".join(sorted(ids))).encode("utf-8")).hexdigest()[:12]
    return f"{norm}:{sig}"


def _trim(messages: list[dict], keep_pairs: int = 6, token_limit: int = 0) -> list[dict]:
    """保留 system + 最近若干轮。

    100 万 token 窗口下基本不会触发第二段；一旦触发，说明证据或历史异常膨胀，
    此时从最早的历史对开始丢，保住 system 与最后一轮用户问题。
    """
    trimmed = list(messages)
    if len(trimmed) > 2 + keep_pairs * 2:
        trimmed = [messages[0], messages[1]] + messages[-(keep_pairs * 2) :]
    if token_limit > 0:
        while len(trimmed) > 3 and estimate_tokens(trimmed) > token_limit:
            del trimmed[1:3]
    return trimmed


class Engine:
    def __init__(self, cfg: Config, retriever: Retriever | None = None, driver: Driver | None = None) -> None:
        self.cfg = cfg
        self.retriever = retriever or Retriever(cfg)
        self.driver = driver or build_driver(cfg)
        self.verifier = Verifier(self.retriever, cfg.verify)
        self.gates = GateEvaluator(cfg.loop)
        # 上下文适配：取循环预算与声明窗口的 80% 中较小者。
        # 窗口按需求设为 100 万，但预算才是真正的闸门，二者不能互相替代。
        window = int(getattr(cfg.llm, "context_window", 0) or 0)
        self.context_limit = min(cfg.loop.token_budget, int(window * 0.8)) if window else cfg.loop.token_budget

    def run(
        self,
        question: str,
        session_id: str | None = None,
        trace_dir: str | Path = "logs",
        on_event=None,
        history: list[dict] | None = None,
        trace_kind: str = "",
        trace_meta: dict | None = None,
        trace_source: str = "",
    ) -> RunResult:
        """执行一次作答，并在观测层开一条根 trace。

        观测是旁路：观测库不可用时本方法的行为与接入前完全一致，
        返回值只多一个 trace_id 字段（空串表示未记录）。

        `trace_source` 决定轨迹落到哪个文件（见 `trace_path_for`）：
        真实问答默认进 `traces.jsonl`，demo / test / eval / verify 各进独立文件。
        不区分来源会让「通过率」这类统计被重复的演示题稀释——
        历史上就有单题重复 648 次、占样本 38% 的记录。
        """
        kind = trace_kind or ("chat" if session_id else "qa")
        source = trace_source or kind
        # 全局轨迹目录可由环境变量覆盖：单元测试与离线演示用它把轨迹整体
        # 重定向到临时目录，避免污染 logs/traces.jsonl（那是真实运行的纯净样本）。
        trace_dir = os.environ.get("CIVIL_QA_TRACE_DIR") or trace_dir
        with observe_trace(
            name="qa.run",
            kind=kind,
            session_id=session_id,
            question=question,
            model=self.cfg.llm.model,
            provider=self.cfg.llm.provider,
            meta=trace_meta,
        ) as tr:
            res = self._run(question, session_id, trace_dir, on_event, history, source)
            self._enrich(res, question)
            res.trace_id = tr.id
            tr.set_session(res.session_id)
            tr.finish(res)
            return res

    def _run(
        self,
        question: str,
        session_id: str | None = None,
        trace_dir: str | Path = "logs",
        on_event=None,
        history: list[dict] | None = None,
        trace_source: str = "qa",
    ) -> RunResult:
        tracer = Tracer(
            trace_path_for(trace_dir, trace_source),
            session_id,
            on_event=on_event,
            source=trace_source,
        )
        sid = tracer.session_id
        t0 = time.time()
        tracer.event("start", question=question)

        # 前置分支：超范围问题不进循环，直接引导
        blocked = out_of_scope(question)
        if blocked:
            ans = SCOPE_GUIDANCE.get(blocked, "该问题超出本系统的民事法律咨询范围。") + "\n\n" + DISCLAIMER
            tracer.event("blocked", reason=blocked)
            return RunResult(
                status="blocked",
                answer=ans,
                elapsed_s=time.time() - t0,
                checks=[f"scope:{blocked}"],
                trace_path=str(tracer.path),
                session_id=sid,
            )

        smalltalk = is_smalltalk(question)
        # 指代消解接线（P1-6，Task 6.1）：多轮追问里的「那/它/上面说的」需要
        # 把上轮先验并入本轮再检索。单轮（history 为空）与无指代词时，
        # analyze_with_history 原样返回 analyze(question) 的结果，行为逐位不变。
        intent = analyze_with_history(question, history)
        tracer.event("intent", **intent.to_dict())
        state = LoopState(start_ts=time.time())
        pool = EvidencePool()
        # 生成纪律（默认关，三个开关彼此独立）：
        #   - `frame`/`tracker`：作答前拆解 + 错误驱动修复（discipline / repair）
        #   - `budget`：引用数量预算（refbudget）
        # 全关时下面三行只做两次 env 读取，不产生任何行为差异。
        frame = discipline.decompose(question) if discipline.switch_on() else None
        tracker = repair.RepairTracker(repair.max_repairs_from_env()) if frame is not None else None
        budget = refbudget.budget_from_env(getattr(self.cfg.verify, "max_refs", 0))
        if frame is not None:
            tracer.event("answer_frame", **frame.to_dict())
        if budget is not None:
            tracer.event("ref_budget", **budget.to_dict())
        messages: list[dict] = [
            {"role": "system", "content": build_system_prompt()},
        ]
        # 多轮投影：只回填最近若干轮，且对单条长度设上限，防止上下文被历史挤爆。
        # 100 万窗口下这两项可以放宽，但仍要设上限——历史无界增长会让每轮请求线性变贵。
        hp = max(1, int(getattr(self.cfg.loop, "history_pairs", 6)))
        hmax = max(200, int(getattr(self.cfg.loop, "history_max_chars", 800)))
        for h in (history or [])[-hp * 2 :]:
            content = str(h.get("content") or "").strip()
            if content:
                messages.append({"role": h.get("role", "user"), "content": content[:hmax]})
        messages.append({"role": "user", "content": f"用户问题：{question}"})
        ever_searched = False
        attempts = 0
        nudge_sent = False
        zero_nudge_sent = False

        def _norm(q: str) -> str:
            """查询归一：只保留字母、数字与汉字，忽略标点/空白/大小写差异。

            用来判断「这是不是同一个查询」。重复动作不会带来新证据，应当拒绝；
            而真正换了一个查询时必须放行——那是多轮检索的正当代价。
            """
            return "".join(ch for ch in (q or "").lower() if ch.isalnum())

        def _is_repeat(q: str) -> bool:
            """这个查询是否已经原样执行过。"""
            n = _norm(q)
            return bool(n) and n in state.searched_queries

        def _idle(error: str = "") -> None:
            """记一轮空转：本轮的决策既没有产生检索、也没有走到提交答案。

            只有「无效决策 / 协议纠偏 / 动作被拒 / 为空计划」这几条 continue 路径算空转，
            检索与交卷都会清零（见 `_progressed`）。

            **模型调用失败（网络/端点）不计入空转。**
            这一条很关键：`driver` 在 API 调用失败时返回
            `Decision(valid=False, error="模型调用失败: ...")`，若把它也算作空转，
            一次网络抖动连坏 3 次就会被 `idle_loop` 判成「模型卡住」而降级
            ——实测 v3 里 6 道题正是这样被误判（3-5 次 SSL EOF 后触发 idle_loop）。
            网络故障应交由重试与降级日志表达，不该伪装成编排层缺陷。
            """
            low = (error or "").lower()
            if "模型调用失败" in low or "connecterror" in low or "ssl" in low:
                state.call_failures += 1
                tracer.event(
                    "call_failure", turn=state.turn, failures=state.call_failures, error=error[:120]
                )
                return
            state.idle_rounds += 1
            tracer.event("idle_round", turn=state.turn, idle_rounds=state.idle_rounds)

        def _progressed() -> None:
            """本轮确实推进了（检索执行了或答案交了），空转计数清零。"""
            state.idle_rounds = 0

        while True:
            state.turn += 1
            gate = self.gates.evaluate(state, time.time())
            if gate.triggered:
                tracer.event("gate_triggered", gate=gate.name, reason=gate.reason, turn=state.turn)
                # idle_loop 与其他资源门控的区别：它说明「模型卡住了」，而不是「资源用完了」。
                # 卡住时最值钱的东西是已经检索到的条文 —— 直接降级会把它们连同作答机会一起丢掉。
                # 因此先给一次强制作答机会，让证据转成正答；只有强制作答也失败才降级。
                # 这条与 `stuck_on_search` 的处理保持一致（两处都是「模型行为异常但仍可挽救」）。
                if gate.name == "idle_loop" and pool.items:
                    forced = self._force_answer(
                        messages, question, pool, state, tracer, t0, attempts
                    )
                    if forced is not None:
                        return forced
                return self._degrade(gate.name, gate.reason, pool, state, tracer, t0)

            # 检索预算过半仍未交卷 -> 强制提醒（只发一次）
            if attempts == 0 and state.actions >= 4 and not nudge_sent and not smalltalk:
                nudge_sent = True
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "［系统提示］检索预算已用去大半，你尚未提交任何答案。"
                            "请立即基于现有证据调用 submit_answer；"
                            "若证据确实不足，请在答案中说明已检索范围并声明无法回答。"
                        ),
                    }
                )
                tracer.event("nudge", actions=state.actions)

            # 零新增证据的强提醒：必须在门控判定**之前**给模型一次改口机会。
            #
            # 门控在每轮开头评估，而 no_progress_rounds 默认 2 —— 模型第二次零新增检索后，
            # 下一轮开门就已被判降级，上一轮追加的那句温和提示根本没机会起作用
            # （实测 100 题里 95 题这样降级）。模型真正需要的是「不要再查了，直接作答」这条明确指令。
            if state.new_evidence_per_round and state.new_evidence_per_round[-1] == 0 and not zero_nudge_sent:
                zero_nudge_sent = True
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "［系统提示］上一轮检索没有新增任何条文。重复相同或近似的查询不会带来新证据。"
                            "请立即调用 submit_answer 基于现有条文作答；"
                            "若现有条文确实不足以回答，就在答案中说明已检索范围并声明无法回答。"
                            "禁止再发起检索。"
                        ),
                    }
                )
                tracer.event("nudge_zero", actions=getattr(state, "actions", 0))

            runtime = Runtime(question=question, evidence=pool, turn=state.turn)
            decision = self.driver.decide(
                _trim(messages, self.cfg.loop.history_pairs, self.context_limit), runtime
            )
            state.tokens += estimate_tokens(messages, decision.raw)
            if decision.args.get("_completion_tokens"):
                state.tokens += int(decision.args["_completion_tokens"])
            tracer.event(
                "decision",
                turn=state.turn,
                tool=decision.tool,
                valid=decision.valid,
                error=decision.error,
                # FC 通道诊断（2026-11-24）：`native_call` 是「本轮决策来自原生
                # tool_calls 而非 JSON 文本」的唯一字段。不落轨迹就无法事后判断
                # fc_ok——E2 首跑只能靠耗时推断「FC 大量降级」，这是诊断缺口。
                native_call=decision.native_call,
                args={k: v for k, v in decision.args.items() if not k.startswith("_")},
                # 非法决策必须留下**原始输出开头**：只记 error 时，
                # 「连续 3 次报同一 column 值」这类确定性行为无法定位，只能猜。
                # 限 300 字符，避免把长答案灌进轨迹。
                raw_head=((decision.raw or "")[:300] if not decision.valid else ""),
            )

            # 协议层纠偏：非法输出不炸链路，反馈后继续。
            #
            # 但连续非法必须收口（2026-11-07 全量实测 178 次解析失败）：
            # 同一 session 连续 3 次报**完全相同的 column 值**，说明模型对协议纠偏
            # 无响应（与「零引用重试」同源，byte-identical output）。继续喂反馈只是烧 token，
            # 而且会让归因落在 `idle_loop`（编排层）而不是 `protocol_failure`（协议层）。
            #
            # 阈值取 2：给一次改口机会（正常模型一次纠偏就能写出合法 JSON，
            # `test_protocol_error_recovers` 钉住的正是这条路），第二次仍非法即判定无望。
            if not decision.valid:
                state.actions += 1
                # 关键分流（2026-11-15）：传输层失败（HTTP 429/5xx、超时）**不是**协议违规。
                #
                # 实测依据：JSON 模式下 59 次非法决策里 58 次是 429、0 次语法错误，却仍有
                # 10 次 `protocol_failure` 把题判死。根因是引擎只看 `valid` 一个布尔位，
                # 于是「端点数次限流后放弃」被记成「模型连续 2 次写非法 JSON」。
                #
                # 两者的正确处置不同：
                #   - 协议违规：纠偏后让模型重写，连续 2 次说明它对纠偏无响应 → 收口
                #   - 传输失败：模型能力无关，退避后再试；给到 3 次（比协议多 1 次）
                #     才收口，且归因落 `transport_failure` 而不是污染 `protocol_failure`
                if decision.transport_error:
                    state.transport_failures += 1
                    tracer.event(
                        "decision_transport_error",
                        turn=state.turn,
                        n=state.transport_failures,
                        error=(decision.error or "")[:160],
                    )
                    if state.transport_failures >= 3:
                        tracer.event(
                            "gate_triggered",
                            gate="transport_failure",
                            reason=f"连续 {state.transport_failures} 次传输失败（限流/网络）",
                            turn=state.turn,
                        )
                        return self._degrade(
                            "transport_failure",
                            f"连续 {state.transport_failures} 次传输失败（限流/网络），"
                            "上游不可用，本次不作答",
                            pool,
                            state,
                            tracer,
                            t0,
                        )
                    # 退避后重试同一步：不再往历史里灌「你写错了」的纠偏提示，
                    # 因为模型没写错——灌纠偏反而会让它怀疑自己的正确输出。
                    time.sleep(min(2 ** state.transport_failures, 6))
                    continue

                state.invalid_decisions += 1
                tracer.event(
                    "decision_invalid",
                    turn=state.turn,
                    n=state.invalid_decisions,
                    error=(decision.error or "")[:160],
                    raw_head=(decision.raw or "")[:300],
                )
                if state.invalid_decisions >= 2:
                    tracer.event(
                        "gate_triggered",
                        gate="protocol_failure",
                        reason=f"连续 {state.invalid_decisions} 次输出非法 JSON",
                        turn=state.turn,
                    )
                    return self._degrade(
                        "protocol_failure",
                        f"连续 {state.invalid_decisions} 次输出非法 JSON，协议层无法继续",
                        pool,
                        state,
                        tracer,
                        t0,
                    )
                messages.append(assistant_message(decision) if decision.raw else {"role": "assistant", "content": "(空)"})
                messages.append({"role": "user", "content": protocol_error_message(decision.error)})
                _idle()
                continue

            # 合法决策即清零：两个计数器都只表达「连续」，不是累计配额。
            # 拿到一次合法决策说明链路恢复，传输失败计数必须跟着归零，
            # 否则全局限流会在整题内累积、把偶发抖动放大成收口。
            state.invalid_decisions = 0
            state.transport_failures = 0

            # 首轮强制交检索计划（寒暄类除外）
            if state.turn == 1 and not smalltalk and decision.tool != "submit_plan":
                messages.append(assistant_message(decision))
                messages.append(
                    {
                        "role": "user",
                        "content": "［协议纠偏］第一轮必须提交检索计划 submit_plan，不得直接作答。请给出 1-4 条互不相同的检索查询。",
                    }
                )
                _idle()
                continue

            if decision.tool == "submit_plan":
                queries = self._dedupe(decision.queries)[: self.cfg.loop.max_plan_queries]
                # 零新增之后：只剔除「已经查过的那些查询」，不阻断全新查询。
                #
                # 上一版在这里无条件拒绝所有检索动作，结果是 Loop 的多轮补查能力被
                # 自己掐死——24 题真实对照里 24/24 会话全部 degraded 于 stuck_on_search，
                # 完成率 0.0，反而低于固定流水线的 41.7%。
                # 那不是「Loop 更差」，是我把它拦住了：差异由 bug 制造，写进论文就是造假。
                if zero_nudge_sent:
                    fresh = [x for x in queries if not _is_repeat(x)]
                    if not fresh:
                        rejected = state.rejected_actions + 1
                        state.rejected_actions = rejected
                        if rejected > 2:
                            tracer.event(
                                "gate_triggered",
                                gate="stuck_on_search",
                                reason="零新增后仍反复请求等价检索",
                                turn=state.turn,
                            )
                            forced = self._force_answer(
                                messages, question, pool, state, tracer, t0, attempts
                            )
                            if forced is not None:
                                return forced
                            return self._degrade(
                                "stuck_on_search",
                                "零新增后仍反复请求等价检索",
                                pool,
                                state,
                                tracer,
                                t0,
                            )
                        messages.append(assistant_message(decision))
                        messages.append(
                            {
                                "role": "user",
                                "content": (
                                    "［动作被拒］这些查询都已经执行过且没有新增证据。"
                                    "请换一个检索角度（换条文、换事实要素），或立即调用 submit_answer。"
                                ),
                            }
                        )
                        tracer.event("search_rejected", reason="equivalent_query", tool="submit_plan")
                        _idle()
                        continue
                    queries = fresh
                if not queries:
                    messages.append(assistant_message(decision))
                    messages.append({"role": "user", "content": "［协议纠偏］检索计划为空。请给出 1-4 条具体查询。"})
                    _idle()
                    continue
                results = self._search(queries, state, tracer, intent, question=question)
                ever_searched = True
                _progressed()
                state.searched_queries.extend(_norm(x) for x in queries)
                new = pool.add_many([r["evidence"] for r in results])
                self._after_search(state, new, tracer)
                if new > 0:
                    # 有新证据就恢复「可以继续检索」：一次零新增只是这一轮没进展，
                    # 不该把整个循环永久锁成只能作答。
                    zero_nudge_sent = False
                    state.rejected_actions = 0
                messages.append(assistant_message(decision))
                messages.append(
                    {
                        "role": "user",
                        "content": self._observation(results, new, len(pool)),
                    }
                )
                continue

            if decision.tool == "search_knowledge":
                q = decision.query
                if not q:
                    messages.append(assistant_message(decision))
                    messages.append({"role": "user", "content": "［协议纠偏］query 不能为空。"})
                    _idle()
                    continue
                # 零新增之后只拒绝「等价查询」，全新查询照常执行。
                #
                # 为什么不能无条件拒绝：24 题真实对照里，模型在收到「不要再查」的
                # 提醒后换的是**新的**检索角度（真的在找证据），却和原样重查一起被拒，
                # 于是 Loop 24/24 全部 degraded、完成率 0.0。
                # 把「没有进展」和「在正确方向上努力」混为一谈，是这次回归的根因。
                if zero_nudge_sent and _is_repeat(q):
                    rejected = state.rejected_actions + 1
                    state.rejected_actions = rejected
                    # 拒绝也要有上限。
                    #
                    # 实测踩过的坑：只拒绝、不设上限时，模型会把「被拒」当成普通反馈，
                    # 继续每轮请求检索，直到 max_turns 才被拦下——100 题对照里
                    # 67/68 个会话都栽在这里，累计 444 次无效拒绝，纯粹烧 token。
                    # 拒绝两次后直接走降级出口，把「已检索条文」交给用户核对。
                    if rejected > 2:
                        tracer.event(
                            "gate_triggered",
                            gate="stuck_on_search",
                            reason="零新增后仍反复请求等价检索",
                            turn=state.turn,
                        )
                        forced = self._force_answer(
                            messages, question, pool, state, tracer, t0, attempts
                        )
                        if forced is not None:
                            return forced
                        return self._degrade(
                            "stuck_on_search",
                            "零新增后仍反复请求等价检索",
                            pool,
                            state,
                            tracer,
                            t0,
                        )
                    messages.append(assistant_message(decision))
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "［动作被拒］这个查询已经执行过，结果没有新增条文。"
                                "请换一个检索角度，或立即调用 submit_answer。"
                            ),
                        }
                    )
                    tracer.event("search_rejected", query=q[:120], reason="equivalent_query")
                    _idle()
                    continue
                results = self._search([q], state, tracer, intent, question=question)
                ever_searched = True
                _progressed()
                state.searched_queries.append(_norm(q))
                new = pool.add_many([r["evidence"] for r in results])
                self._after_search(state, new, tracer)
                if new > 0:
                    zero_nudge_sent = False
                    state.rejected_actions = 0
                messages.append(assistant_message(decision))
                messages.append({"role": "user", "content": self._observation(results, new, len(pool))})
                continue

            # submit_answer
            attempts += 1
            # **提交答案一律算推进**，不论验收是否通过。
            #
            # 早期实现只在检索与「验收通过」时清零，导致「模型认真作答、但被验收打回重试」
            # 这条路径既不增也不清 idle_rounds，计数停在旧值上继续累积 —— 实测直接误杀了
            # T09/T15/T16 三题（v1 里它们 2 轮就 passed，v2 却在第 4 轮被 idle_loop 腰斩）。
            # 空转的定义是「既没检索也没交卷」，交卷本身就该算作进展。
            _progressed()
            # v7 论证维度补引（默认关：关闭时 answer_for_verify 与 decision.answer 同一字符串）
            answer_for_verify = self._dimension_augmented(decision, pool)
            # 引用数量预算（默认关）：在 verify **之前**做确定性去重与裁剪。
            # 为什么必须在代码层做：verdict.py:208 的 `len(report.ok) > max_refs` 是唯一的
            # 硬执行点，只改提示词（protocol.py:207 那句硬编码「最多引 6 条」）等于没改。
            # 只删 `<ref/>` 标签，不动正文——与 verdict「删的是引用，不是论证内容」同一立场。
            if budget is not None:
                trim = refbudget.trim_answer(answer_for_verify, budget)
                answer_for_verify = trim.answer
                state_trace = trim.to_dict()
                if trim.changed:
                    tracer.event("ref_trim", **state_trace)
            verdict = self.verifier.verify(
                answer_for_verify,
                evidence_ids=pool.ids,
                ever_searched=ever_searched,
                question=question,
            )
            tracer.event(
                "verify",
                attempt=attempts,
                status=verdict.status,
                step=verdict.step,
                checks=verdict.checks,
                citations=[c.article_id for c in verdict.citations],
                stripped=verdict.stripped,
            )

            if verdict.status == "pass":
                return self._finish(verdict, state, tracer, t0, pool, attempts)
            if verdict.status == "give_up":
                return self._finish(verdict, state, tracer, t0, pool, attempts)

            # 「答案指纹重复」保护：重试时交回**逐字相同**的答案，说明模型已失去改口能力，
            # 继续重试只会白烧 token。
            #
            # 实测（2026-11-07 全量）：T07 连续 4 次提交**同为 8 个字的同一句结论**
            # （"不能直接全额偿还"），消耗 42,835 token 后被 retry_exhausted 判死；
            # 同类形态 T65(48/47/47)、T79(44/39/39)、T93(36/44/39)，合计约 19 万 token 无产出。
            #
            # **但它只能在「本次打回没有具体原因」时提前收口。**
            # 我第一版让它无条件替换原 check，结果 fabricate（编造条号）/dangling（悬空引用）/
            # repealed（废止法）三条路径的 `retry_exhausted` 全被改写成 `repeated_answer` ——
            # 用一个粗粒度信号覆盖了三个精确的失败原因，诊断信息被抹平，这是退步。
            #
            # 故：仅当 checks 里没有任何「实质性拒绝原因」时，才用指纹重复提前判死；
            # 否则把重复次数作为附加事件记录，原 check 保持不变，让诊断信息留存。
            # `refs:N` 是引用数量标记、不是拒绝原因，与泛化项同等对待；
            # 真正需要保留的是 dangling / number_anchor / repealed / no_answer_claim 这类
            # 「说明了为什么不合格」的 check —— 它们才是诊断信息。
            # 「是否已无任何可执行的修复方向」由 `repeat_is_unrecoverable()` 单点判定，
            # 判据与证伪条件集中在模块顶部（`REPEAT_UNRECOVERABLE_CHECKS`）。
            # 判死只在「答案逐字未变 + 只有泛化原因」时发生；重试上限仍由
            # `verify_max_retries` 兜底，`refusal.py:118` 依赖 `checks` 含 `repeated_answer`
            # 的归类语义不变（只收窄触发条件，不删该出口）。
            unrecoverable = repeat_is_unrecoverable(verdict.checks)
            ans_norm = " ".join((decision.answer or "").split())
            if ans_norm and ans_norm == state.last_answer:
                state.repeated_answers += 1
            else:
                state.repeated_answers = 0
            state.last_answer = ans_norm

            if state.repeated_answers >= 1:
                if not unrecoverable:
                    # 有具体原因（含带专用补救动作的 `no_citation`）：保留它，只额外记录重复，
                    # 继续正常重试流程，让下方 rescue / repair 分支把定向提示真正发出去
                    tracer.event(
                        "answer_repeated",
                        turn=state.turn,
                        attempts=attempts,
                        reason=(verdict.checks or []),
                    )
                else:
                    # 只有泛化原因（缺引用/空答案）且答案逐字未变：不可能改好，提前收口
                    tracer.event(
                        "gate_triggered",
                        gate="repeated_answer",
                        reason="重试提交了与上次逐字相同的答案，且无具体改进方向",
                        turn=state.turn,
                        attempts=attempts,
                    )
                    give = VerdictResult(
                        status="give_up",
                        answer=(
                            "抱歉，本次回答未能通过引用核验。为避免给出无法核实依据的法律结论，"
                            "本系统暂不作答。你可以补充更具体的事实（时间、金额、合同约定等）后重试。"
                            + ("\n\n" + DISCLAIMER)
                        ),
                        checks=["repeated_answer"],
                        step="repeated_answer",
                    )
                    return self._finish(give, state, tracer, t0, pool, attempts)

            # 打回重写：反馈以消息形式回注，模型下一轮必然看到。
            #
            # 生成纪律开启时，把「无差别重试」换成**错误驱动修复**：先按缺陷分流
            # （缺证据 / 缺要点 / 结论含糊 / 引用不匹配 / 引用超限 / 超范围），
            # 再给出定向指令；只有前两类允许重新检索。关闭时 feedback 原样等于 verdict.feedback。
            feedback = verdict.feedback
            if tracker is not None and frame is not None:
                defects = repair.classify_from_checks(verdict.checks, len(pool))
                cov = discipline.question_coverage(frame, decision.answer)
                structure = discipline.detect_structure_defects(
                    frame, decision.answer, has_evidence=bool(pool.ids), coverage=cov
                )
                all_defects = tuple(dict.fromkeys(defects + structure))
                # 先回填上一轮修复的**结果**（resolved / unchanged / changed_but_unresolved），
                # 再给这一轮的计划——两者都落轨迹，逐题可复盘。
                outcome = tracker.note_outcome(all_defects)
                if outcome:
                    tracer.event(
                        "repair_outcome", outcome=outcome, round=len(tracker.records)
                    )
                plan = tracker.plan(all_defects, cov, frame)
                if plan is not None and plan.feedback:
                    feedback = verdict.feedback + "\n\n" + plan.feedback
                tracer.event(
                    "repair_plan",
                    defects=list(all_defects),
                    coverage=cov.to_dict(),
                    plan=(plan.to_dict() if plan is not None else None),
                )
            messages.append(assistant_message(decision))
            messages.append({"role": "user", "content": feedback})

            # `no_citation` 的专用补救：零引用意味着答案没有任何可核验依据，
            # 而只回注「请补充引用」会把模型逼进「反复重写同一段无引用正文」的死循环
            # ——实测 24 题里有 6 题（T08/T18/T55/T85/T88/T92）就是这样烧到 max_turns，
            # 平均 2.1–2.5 万 token，最终 0 引用 0 产出。
            # 正确做法是明确允许它**重新检索一次**来拿到可引用的条文。
            if "no_citation" in (verdict.checks or []):
                # 塌缩程序化兜底（P1-1，`CIVIL_QA_COLLAPSE_RESCUE` 默认关）：
                # 取证（P1 交付总结 §五）：`no_citation` 打回后模型连续提交
                # byte-identical 长答案（T09 226-315 字），rescue 消息对这类失败无效。
                # 触发三条件：开关开 + 答案 ≥ MIN_ANSWER_CHARS（长塌缩）+
                # 本次与上次逐字相同（复用上方 `state.repeated_answers` 指纹机制，
                # 证明模型对反馈零响应，继续打回只烧 token）。
                # 程序在句末插入证据池高置信条文引用后重走完整验收；插不上就保持
                # 原路径（宁可少引，不程序性编造）。关闭时本分支零执行。
                if (
                    collapse_rescue.switch_on()
                    and len(decision.answer or "") >= collapse_rescue.MIN_ANSWER_CHARS
                    and state.repeated_answers >= 1
                ):
                    ev_items = [
                        (e.id, e.text)
                        for e in sorted(pool.items.values(), key=lambda x: x.article_no)
                    ]
                    rescued, inserted_ids = collapse_rescue.insert_refs(
                        decision.answer, ev_items
                    )
                    if inserted_ids:
                        tracer.event(
                            "collapse_rescue",
                            inserted=inserted_ids,
                            prev_chars=len(decision.answer),
                        )
                        re_verdict = self.verifier.verify(
                            rescued,
                            evidence_ids=pool.ids,
                            ever_searched=ever_searched,
                            question=question,
                        )
                        if re_verdict.passed:
                            return self._finish(
                                re_verdict, state, tracer, t0, pool, attempts
                            )
                _progressed()  # 打回本身不是空转，是系统主动要求补证
                # 并列给出可引条文 id（取证与理由见 `no_citation_rescue_message`）。
                # 按 `article_no` 排序而非 `pool.ids`：后者是 set，顺序不稳定，
                # 提示词内容会随运行漂移，破坏「同配置可复现」这条前提。
                avail = [
                    e.id for e in sorted(pool.items.values(), key=lambda x: x.article_no)
                ]
                prev_chars = len(decision.answer or "")
                messages.append(
                    {
                        "role": "user",
                        "content": no_citation_rescue_message(
                            avail,
                            attempt=attempts,
                            prev_chars=prev_chars,
                            evidence=len(pool),
                        ),
                    }
                )
                tracer.event(
                    "no_citation_rescue",
                    attempt=attempts,
                    evidence=len(pool),
                    offered=min(len(avail), NO_CITATION_OFFER_LIMIT),
                    prev_chars=prev_chars,
                )

            if attempts >= 1 + self.cfg.loop.verify_max_retries:
                give = VerdictResult(
                    status="give_up",
                    answer=(
                        "抱歉，本次回答未通过引用核验。为避免给出无法核实依据的法律结论，"
                        "本系统暂不作答。" + ("\n\n" + DISCLAIMER)
                    ),
                    checks=["retry_exhausted"],
                    step="retry_exhausted",
                )
                return self._finish(give, state, tracer, t0, pool, attempts)

    # ---------------- 内部方法 ----------------

    def _enrich(self, res: RunResult, question: str) -> RunResult:
        """单点出口：补 Question Coverage 与分级拒答字段。

        为什么放在 `run()` 而不是 `_run()` 的每个 return 点：`_run` 有 8 个出口
        （blocked / pass / give_up / 各门控降级 / repeated_answer / retry_exhausted），
        逐处插入会把「补字段」这件事散成 8 份，任何新增出口都会漏。这里一次收口，
        且两个开关都关时**什么都不做**——返回值与改动前逐位相同。
        """
        if discipline.switch_on():
            frame = discipline.decompose(question)
            cov = discipline.question_coverage(frame, res.answer)
            res.answer_frame = frame.to_dict()
            res.coverage = cov.to_dict()
            res_struct = discipline.detect_structure_defects(
                frame, res.answer, has_evidence=bool(res.evidence_ids), coverage=cov
            )
            if res_struct:
                res.checks = list(res.checks) + [f"structure:{d}" for d in res_struct]
        if refusal.switch_on():
            info = refusal.classify(
                res.status, res.checks, res.gate, coverage=res.coverage or None
            )
            res.answer_class = info.answer_class
            res.reason_code = info.reason_code
            logger.info("qa.answer_tier %s", info.log_line())
        # 主体一致性软检查（原型，默认关）：2026-11-24 人工质检发现 T47 类缺陷
        # （成年家长帮工受伤，答案却引用「无民事行为能力人在教育机构」的条文），
        # 能通过全部机器验收。这里只**留痕**（追加 checks 诊断项），不改 status、
        # 不改 answer——先统计误报率，再决定是否门控。开关关时逐位不变。
        if subject_check.switch_on() and res.citations:
            texts: dict[int, str] = {}
            for c in res.citations:
                try:
                    art = self.retriever.get(c.article_id)
                except Exception:  # noqa: BLE001 诊断不得让主链路崩掉
                    art = None
                if art is not None:
                    texts[c.article_no] = art.text
            diag = subject_check.check_subject(question, res.citations, texts)
            if diag:
                res.checks = list(res.checks) + diag
        return res

    def _force_answer(
        self,
        messages: list[dict],
        question: str,
        pool: EvidencePool,
        state: LoopState,
        tracer: Tracer,
        t0: float,
        attempts: int,
    ) -> RunResult | None:
        """拒绝额度用尽后，强制模型基于现有证据作答。

        为什么不直接降级：24 题真实对照里，模型卡在同一句查询上，
        系统拒绝两次就把整个会话判死，已检索到的 10 条条文连同作答机会一起丢弃，
        Loop 完成率 0.0、反而低于固定流水线的 41.7%。
        差异由「收口策略」制造，不是架构差异——写进论文就是造假。

        本方法的立场：检索通道由系统关闭，但「作答」这条路必须留到最后。
        模型能给出答案就照常走五步验收；验收不过就是合法拒答或如实失败。
        出口因此从单一死路变成三类（passed / give_up / degraded）。
        """
        probe = list(messages)
        probe.append(
            {
                "role": "user",
                "content": (
                    "［强制作答］检索通道已关闭：检索机会已用尽。"
                    "现在只能调用 submit_answer；answer 必须基于上文已给出的条文，"
                    '并用 <ref id="《民法典》#第N条"/> 标注依据。'
                    "若现有条文确实不足以回答，请直接说明已检索范围并声明无法回答。"
                    "禁止输出 submit_plan 或 search_knowledge。"
                ),
            }
        )
        trial = max(1, attempts)
        for i in range(2):
            decision = self.driver.decide(
                _trim(probe, self.cfg.loop.history_pairs, self.context_limit),
                Runtime(question=question, evidence=pool, turn=state.turn),
            )
            state.tokens += estimate_tokens(probe, decision.raw)
            tracer.event(
                "force_answer",
                attempt=i + 1,
                tool=decision.tool,
                valid=decision.valid,
                error=decision.error,
            )
            if not decision.valid or decision.tool != "submit_answer":
                probe.append(
                    assistant_message(decision)
                    if decision.raw
                    else {"role": "assistant", "content": "(空)"}
                )
                probe.append(
                    {
                        "role": "user",
                        "content": "［格式错误］只接受 submit_answer。请按 JSON 协议重新输出。",
                    }
                )
                continue
            verdict = self.verifier.verify(
                decision.answer,
                evidence_ids=pool.ids,
                ever_searched=bool(pool.ids),
                question=question,
            )
            tracer.event(
                "verify",
                attempt=trial,
                status=verdict.status,
                step=verdict.step,
                checks=verdict.checks,
                citations=[c.article_id for c in verdict.citations],
                forced=True,
            )
            if verdict.status in {"pass", "give_up"}:
                return self._finish(verdict, state, tracer, t0, pool, trial)
            probe.append(assistant_message(decision))
            probe.append({"role": "user", "content": verdict.feedback})
        return None

    def _search(
        self,
        queries: list[str],
        state: LoopState,
        tracer: Tracer,
        intent=None,
        question: str = "",
    ) -> list[dict]:
        out: list[dict] = []
        for raw_q in queries:
            # 模型常在查询里「猜条号」（如第七百一十三条）。这是臆测而非事实，
            # 若原样送进检索，条号通道会把它当成硬命中并放大噪声，必须先剥离。
            q = _ARTICLE_MENTION.sub("", raw_q).strip() or raw_q
            # `question` 是**原始问题**，不是模型拆出的子查询：适用性事实抽取
            # （年龄→行为能力、主体身份）必须基于原始问题——子查询里通常没有「5 岁女儿」
            # 这类事实，只看子查询会让 facts 恒为空，重排信号等于没用。
            # 适用性开关关闭时 hybrid 侧整段不执行，返回值逐位等于改动前。
            hits = self.retriever.search(
                q,
                self.cfg.retrieval.top_k,
                intent=intent,
                use_domain_prior=self.cfg.retrieval.domain_prior,
                question=question or None,
            )
            ids = [h.article.id for h in hits]
            state.fingerprints.append(_fingerprint(q, ids))
            state.actions += 1
            # raw_query 也落轨迹：否则「模型写了条号被剥掉」这件事在实验数据里看不见
            tracer.event(
                "search",
                query=q,
                raw_query=raw_q,
                stripped=bool(_ARTICLE_MENTION.search(raw_q)),
                hits=ids,
                top_scores=[round(h.score, 4) for h in hits[:3]],
                sources=[h.source for h in hits[:3]],
                retrieval=getattr(self.retriever, "health", {}),
            )
            for h in hits:
                ev = Evidence.from_article(h.article, q, state.turn, h.score, h.source)
                out.append({"evidence": ev, "id": ev.id, "text": ev.text})
        # 同一轮内按证据 ID 去重，保留得分最高者
        best: dict[str, dict] = {}
        for r in out:
            cur = best.get(r["id"])
            if cur is None or r["evidence"].score > cur["evidence"].score:
                best[r["id"]] = r
        return list(best.values())

    def _after_search(self, state: LoopState, new_count: int, tracer: Tracer) -> None:
        state.new_evidence_per_round.append(new_count)
        if new_count == 0:
            state.no_progress_rounds += 1
        else:
            state.no_progress_rounds = 0
        tracer.event("evidence_delta", new=new_count, no_progress_rounds=state.no_progress_rounds)

    def _observation(self, results: list[dict], new_count: int, total: int) -> str:
        cap = self.cfg.loop.observation_max_chars
        blocks = []
        for r in sorted(results, key=lambda x: -x["evidence"].score)[:12]:
            text = r["text"]
            if len(text) > cap:
                text = text[:cap] + "\n……（已截尾）"
            blocks.append(f'<evidence id="{r["id"]}">\n{text}\n</evidence>')
        head = f"［检索结果］本轮新增 {new_count} 条，证据池累计 {total} 条。"

        # 零新增时的引导必须与正常情况不同。
        # 原先两种情况都说「不足再用 search_knowledge 补查一次」，模型于是把同一道题
        # 原样再检索一遍（实测：同一 query 连发 3 次、新增 0 条，最后被判 no_progress 降级）。
        # 这是提示词层的缺陷，不是门控的：门控只是如实拦下了一次没有进展的循环。
        if new_count == 0:
            tail = (
                "\n\n［重要］本轮没有检索到任何新条文——已检索过的内容不会因为再查一次而变多。"
                "请立即基于现有证据调用 submit_answer；"
                "若现有条文确实不足以回答，就说明缺少哪一类依据，并列出可核对的现有条文。"
                "**不要再用相同或近似的查询检索。**"
            )
        else:
            tail = (
                "\n\n［请判断］现有证据是否足以作答：足够则立即调用 submit_answer；"
                "不足再用 search_knowledge 补查一次，并说明还缺哪一类条文。"
            )
        return head + "\n" + "\n".join(blocks) + tail

    @staticmethod
    def _dedupe(items: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for x in items:
            k = "".join(ch for ch in x if ch.isalnum())
            if k and k not in seen:
                seen.add(k)
                out.append(x)
        return out

    def _dimension_augmented(self, decision, pool: EvidencePool) -> str:
        """v7 论证维度补引：默认关，关闭时返回 `decision.answer`，逐位不变。

        候选严格取自**本轮证据池**（`pool.items` 里每条都带正文），不回到
        Retriever 重取——证据池就是模型实际看到过的那批条文，这是补引的边界。
        `max_refs` 在补引前就判掉：验收层（verdict.py:208）是「超过上限即打回」，
        补完再截断等于人为制造一次打回。
        """
        from .citation import augment_answer_with_dimensions

        return augment_answer_with_dimensions(
            decision.answer,
            decision.dimensions,
            [(e.id, e.text) for e in pool.items.values()],
            max_refs=int(getattr(self.cfg.verify, "max_refs", 0) or 0),
        )

    def _finish(self, verdict: VerdictResult, state: LoopState, tracer: Tracer, t0: float, pool: EvidencePool, attempts: int) -> RunResult:
        answer = verdict.answer
        if verdict.status == "pass" and answer and DISCLAIMER not in answer:
            answer = answer.rstrip() + "\n\n> " + DISCLAIMER
        tracer.event(
            "final",
            status=verdict.status,
            rounds=state.turn,
            tokens=state.tokens,
            citations=[c.article_id for c in verdict.citations],
        )
        return RunResult(
            status="passed" if verdict.status == "pass" else "give_up",
            answer=answer,
            citations=verdict.citations,
            rounds=state.turn,
            tokens=state.tokens,
            elapsed_s=time.time() - t0,
            attempts=attempts,
            evidence_ids=pool.id_list(),
            checks=verdict.checks,
            trace_path=str(tracer.path),
            session_id=tracer.session_id,
        )

    def _degrade(self, gate: str, reason: str, pool: EvidencePool, state: LoopState, tracer: Tracer, t0: float) -> RunResult:
        answer = (
            f"抱歉，本次回答未能完成。系统在第 {state.turn} 轮触发资源门控【{gate}】（{reason}），"
            "为避免在证据不足时给出不可靠的法律结论，暂不作答。你可以补充更具体的事实（时间、金额、合同约定等）后重试。"
        )
        citations: list[Citation] = []
        if len(pool) > 0:
            answer += f"\n\n已检索到 {len(pool)} 条相关条文，可供你自行核对："
            for ev in sorted(pool.items.values(), key=lambda x: x.article_no)[:3]:
                citations.append(
                    Citation(
                        article_id=ev.id,
                        law=ev.law,
                        article_no=ev.article_no,
                        article_no_cn=ev.article_no_cn,
                        snippet=ev.text[:120].replace("\n", " "),
                    )
                )
                answer += f"\n- {ev.id}"
        answer += "\n\n> " + DISCLAIMER
        tracer.event("final", status="degraded", rounds=state.turn, tokens=state.tokens, gate=gate)
        return RunResult(
            status="degraded",
            answer=answer,
            citations=citations,
            rounds=state.turn,
            tokens=state.tokens,
            elapsed_s=time.time() - t0,
            gate=gate,
            gate_reason=reason,
            evidence_ids=pool.id_list(),
            checks=[f"gate:{gate}"],
            trace_path=str(tracer.path),
            session_id=tracer.session_id,
        )
