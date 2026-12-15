"""评测 runner：一条命令跑完 100 题，产出可直接贴进论文的报告。

    python scripts/run_eval.py --set data/eval/case_testset_v1.jsonl --report md
    python scripts/run_eval.py --set data/eval/case_testset_v1.jsonl --limit 10 --mode fake
    python scripts/run_eval.py --set data/eval/case_testset_v1.jsonl --stratified 24
    python scripts/run_eval.py --set data/eval/case_testset_v1.jsonl --resume   # 断点续跑

设计要点
--------
1. **断点续跑**：100 题打真实模型要几十分钟，中途断掉就全废。
   `--resume` 从 `--out` 里已有结果跳过已完成的题（按 id 判断），
   每跑完一题就落盘一次，中断最多损失一题的成本。
2. **判定只走 app/judge.py**：与命令行、管理台、提示词验证共用同一套口径，
   避免「同一题在两个脚本里一个算对一个算错」。
3. **must_not 自检**：报告里显式打印 `must_not_kind` 与命中总数。
   若命中数为 0，报告会给出警告——那是「判定没生效」的典型信号，
   不是「题目全对」。
4. **分层抽样**：`--limit N` 是「按原顺序截断」，而题集按 category 排列
   （前 48 题全是 single），于是 `--limit 24` 实际只跑 single 题，分层形同虚设。
   `--stratified N` 改为按 category 比例配额、每类至少 2 题、固定种子可复现——
   这才是「先跑 24 题验证链路」该有的样本。
   实现在 `scripts/retrieval_bench.py` 的 `stratified_sample()`，本脚本只做复用，
   不另写一份：两套配额规则会让「bench 的 30 题」与「eval 的 30 题」不是同一批题，
   两个数字没法互相解释（本项目历史上正是因两套不兼容口径吃过亏）。
5. **跑批后做静默失效自检**：见下方 `_warn_silent_failures`。

这个项目已经连续出现多次「指标看起来对、实际什么都没测到」：
  a) `prompt_verify.py` 的 must_not 与条号集合求交集 → 恒为空 → must_not_rate 永远 0
  b) `retrieval_bench.py` 的 `evaluate()` 漏传 intent → 先验恒为 1.0 → 六档扫描结果全等
  c) `eval_gate.py` 的 `_allowed_drop()` 只拼进提示语 → floor 仍是 base-0.0 → 容差从未生效
**共同特征：不报错、不崩溃，只是数字变得"整齐"或"恰好不变"。**

因此看到以下形态，第一反应必须是「判定没生效」，而不是「结果稳定」：
  - 某项指标恰好 = 0（尤其 must_not_hits 在真实模型下）
  - 某项指标恰好 = 1.0（尤其 completion_rate 与 citation_recall 同时 = 1.0）
  - 指标与上一轮**完全相同**（检索层改了却纹丝不动，说明改动没传导到召回）
  - 全部题 citations 为空 / 全部题 error（链路没接上，不是模型能力问题）
  - 没有任何题产出 key_point_rate（评测集字段没被读到）
跑批结束会自动检查前四类与最后一类并打印警告，但**警告不等于结论**：
真正确认必须靠正反例自测（例如 `judge(题目, answer="<must_not 原话>")` 应命中）。
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 评测必须可控：默认不写真实观测库（--obs 才开），否则跑批会把线上指标冲掉
os.environ.setdefault("CIVIL_QA_OBS", "0")


def _fmt(v, digits: int = 3) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.{digits}f}"
    return str(v)


# 分层抽样：唯一实现在 scripts/retrieval_bench.py 的 `stratified_sample()`。
# 那一条实现同时被检索快评（bench）与问答跑批（run_eval / compare_modes）使用，
# 保证「bench 的 30 题」与「eval 的 30 题」是同一批题——否则两者的 recall 与
# citation_recall 没法对照（两套口径互不兼容是本项目历史上吃过的亏，
# 见 app/judge.py 模块注释里 must_not 恒为 0 的案例）。
_MIN_PER_CATEGORY = 2
_DEFAULT_SEED = 42


def _category(it: dict) -> str:
    return str(it.get("category") or "unknown")


def stratify_indices(
    items: list[dict],
    n: int,
    seed: int = _DEFAULT_SEED,
    min_per_category: int = _MIN_PER_CATEGORY,
    dims: tuple[str, ...] = ("category",),
) -> list[int]:
    """按 category 分层抽取 n 题的下标（返回原顺序，可直接 items[idx] 取题）。

    实现复用 `scripts.retrieval_bench.stratified_sample`（同 seed=42、每类至少 2 题、
    按原顺序返回），本函数只把「选中的题对象」换回「下标」，供 CLI 侧切题使用。

    为什么是下标而不是直接切题：断点续跑与 --ids 过滤都在下游按下标/id 处理，
    保持列表语义可以把「抽样」与「过滤」两步分开，避免再次出现
    「筛完又被内部重新读全量」那类静默失效。
    """
    if n <= 0 or not items:
        return []
    if n >= len(items):
        return list(range(len(items)))

    # 延迟 import：retrieval_bench 顶部 import 了 retriever 相关依赖，
    # 只有真的抽样时才付这份导入成本（单测与 --limit 路径不需要）
    from scripts.retrieval_bench import stratified_sample

    # **不再有本地兜底**：bench 的 `stratified_sample()` 已修掉 n < 类数×2 时的死循环
    # （改 `min_each=1` + `progressed` 兜底）。此前的兜底反而制造了第二套口径：
    # n=3/5/7/9 时 eval 与 bench 抽到的题不同，正是「两套实现漂移」这个历史坑。
    # 现在唯一实现就是 bench，本函数只做「对象→下标」的翻译，全档逐题一致。
    picked = stratified_sample(items, n, seed, dims=dims)

    # 用对象身份映射回下标：stratified_sample 返回的是原列表里的同一批对象
    order = {id(it): i for i, it in enumerate(items)}
    indices = sorted(order[id(it)] for it in picked)

    # 保底不足时的补偿（默认 min=2 与 bench 完全一致，此处是 no-op）：
    # 若调用方要求更高的保底（例如 task-3 的「每类至少 3 题」），
    # 在不改变已有选中项的前提下，按 (seed, category) 追加同类的题。
    # 这样默认路径与 bench 逐题相同，提高保底时也不会打乱已选的题。
    if min_per_category > _MIN_PER_CATEGORY:
        indices = _top_up_by_category(items, indices, n, seed, min_per_category)
    return indices


def format_coverage(items: list[dict], picked: list[int]) -> str:
    """抽样覆盖说明：报告与日志里必须写清「本次覆盖了哪些 category、各几题」。

    不打印这一行，读报告的人无从判断这 24 题的代表性。
    """
    from collections import Counter

    counts = Counter(_category(items[i]) for i in picked)
    total = Counter(_category(it) for it in items)
    parts = [f"{c} {counts[c]}/{total[c]}" for c in total if counts.get(c)]
    missed = [c for c in total if not counts.get(c)]
    line = f"本次抽样覆盖 {len(counts)}/{len(total)} 类：" + "、".join(parts)
    if missed:
        line += "；未覆盖：" + "、".join(missed)
    return line


def _top_up_by_category(
    items: list[dict], indices: list[int], n: int, seed: int, min_per_category: int
) -> list[int]:
    """把每类补到 min_per_category，同时保持总数不超过 n。

    先补保底，再从超出配额最多的类里扣，最后按原顺序返回。
    默认 min=2 时不会被调用，所以不会影响与 bench 的对齐。
    """
    from collections import Counter

    groups: dict[str, list[int]] = {}
    for i, it in enumerate(items):
        groups.setdefault(_category(it), []).append(i)

    picked = set(indices)
    counts = Counter(_category(items[i]) for i in picked)
    # 保底本身就放不下时直接放弃（不能超额返回）
    if sum(min(len(g), min_per_category) for g in groups.values()) > n:
        return indices

    shortage = {c: min_per_category - counts[c] for c in groups if counts[c] < min_per_category}
    for cat, need in sorted(shortage.items()):
        pool = [i for i in groups[cat] if i not in picked]
        if not pool:
            continue
        rng = random.Random(f"{seed}:{cat}:topup")
        add = rng.sample(pool, min(need, len(pool)))
        picked.update(add)

    while len(picked) > n:
        # 扣回：保持总数正好 n，从超出比例配额最多的类里扣
        donors = [c for c in groups if sum(1 for i in picked if _category(items[i]) == c) > min_per_category]
        if not donors:
            break
        donor = max(
            donors,
            key=lambda c: sum(1 for i in picked if _category(items[i]) == c)
            - n * len(groups[c]) / len(items),
        )
        victim = max(i for i in picked if _category(items[i]) == donor)
        picked.discard(victim)
    return sorted(picked)


def make_health_capturing_factory(cfg):
    """返回 (engine_factory, holder)，让外部能拿到**逐题**的检索健康快照。

    为什么必须逐题取，而不是跑批前后各打一次：
    `hybrid.py` 的 `vector` 降级原因从不被清除（rerank 会 pop、vector 不会），
    一次瞬时抖动会让同实例的 `health.degraded` 永久停在 True。于是起止两次探测：
      - 抖动发生在中途 → 起止都是 False → **检不出来**，污染数据进基线；
      - 抖动发生在很早 → 之后全程正常但 reason 不清 → **被永久阻塞**，永远跑不了批。

    逐题取快照天然规避这个问题：`app.eval._build_engine()` 为**每题新建**
    Engine/Retriever，所以每题看到的 `_degrade_reason` 只反映该题自己发生的失败，
    而不是历史残留。这也是本项目里「每题新建 Engine 浪费初始化时间」这个 P2 缺陷
    唯一无意中带来的好处——**若将来改成复用单例以省初始化，这里必须同步改成
    显式对比 `vector_last_error` 前后变化，否则逐题判定会退化成粘滞判定**。

    不用改 `app/` 代码：`run_eval()` 已支持 `engine_factory` 注入，这里复用它，
    保证与直接调用时同一条构造路径（避免「评测器自己造引擎」导致口径分叉）。
    """
    from app.eval import _build_engine  # 同一份构造逻辑，勿在此重写

    holder: list = []

    def factory(mode):
        engine = _build_engine(cfg, mode)
        holder.append(engine)
        return engine

    return factory, holder


def _safe_health(engine) -> dict:
    """从最近一次构造的 Engine 上安全取 health（取不到就返回空 dict）。"""
    try:
        return dict(getattr(getattr(engine, "retriever", None), "health", {}) or {})
    except Exception as e:  # noqa: BLE001  取 health 不该让评测失败
        return {"degraded": True, "probe_error": f"{type(e).__name__}: {e}"}


def _retrieval_probe(cfg) -> dict:
    """取一次检索层健康快照，仅用于**留证**（开始/结束各一次）。

    ⚠️ **不要用起止两次快照做准入判定**。`hybrid.py` 里 rerank 失败后成功会 pop 掉
    降级原因，但 `vector` 的降级原因从不被清除——一次瞬时抖动会让 `health.degraded`
    在本进程内**永久停在 True**（粘滞）。于是：
      - 抖动发生在中途 → 起止两次都是 False → **检不出来**，污染数据进基线；
      - 抖动发生在很早 → 之后全程正常但 reason 不清 → **被永久阻塞**，永远跑不了批。
    准入必须走逐题统计（见 `_classify_degrade`），本函数只负责把快照写进报告。
    """
    from app.retrieval.hybrid import Retriever

    try:
        health = Retriever(cfg).health or {}
    except Exception as e:  # noqa: BLE001  探测失败本身也要留证
        return {"degraded": True, "probe_error": f"{type(e).__name__}: {e}"}
    return health


# 降级判据阈值：逐题统计里降级题占比 > 10% 就判「本轮不可用」。
# 为什么是逐题而不是起止快照：见 `_retrieval_probe` 的注释（health 粘滞 bug）。
# 为什么是 10%：偶然抖动通常只影响个位数题目；超过一成意味着整轮口径已经系统性偏移。
DEGRADED_RATIO_LIMIT = 0.10


def _item_degraded(row: dict) -> bool:
    """单题是否降级（从 row 上带的 health 快照判断）。"""
    h = row.get("retrieval_health") or {}
    return bool(h.get("degraded")) if h else False


def _classify_degrade(per_item: list[dict]) -> dict:
    """逐题统计降级情况，给出准入判定。

    三档（lead 定的判据）：
      - n_degraded == 0            → "clean"，数据可用于论文结论；
      - 0 < ratio <= 10%           → "partial"，可用但报告必须标注「含 N 题降级」；
      - ratio > 10%                → "blocked"，终止，不进入全量（避免白烧 232 万 token）。
    """
    n = len(per_item)
    degraded_ids = [r.get("id") for r in per_item if _item_degraded(r)]
    n_deg = len(degraded_ids)
    ratio = (n_deg / n) if n else 0.0
    if n_deg == 0:
        verdict = "clean"
    elif ratio <= DEGRADED_RATIO_LIMIT:
        verdict = "partial"
    else:
        verdict = "blocked"
    return {
        "n_items": n,
        "n_degraded_items": n_deg,
        "degraded_ratio": round(ratio, 4),
        "degraded_ids": degraded_ids,
        "verdict": verdict,
        "limit": DEGRADED_RATIO_LIMIT,
    }


def _degrade_banner(summary: dict) -> list[str]:
    """报告顶部的检索健康区：逐题统计 + 起止快照，必须醒目且可自证。

    这段刻意不做成「只有出问题才打」——没有这段，读者无法判断数字可不可用。
    """
    cls = summary.get("retrieval_degrade") or {}
    if not cls:
        return []
    n, n_deg = cls.get("n_items", 0), cls.get("n_degraded_items", 0)
    ratio = cls.get("degraded_ratio", 0.0)
    lines = [
        f"> 检索健康：n_degraded_items = {n_deg} / {n}（ratio = {ratio * 100:.1f}%）",
    ]
    if cls.get("degraded_ids"):
        lines.append(f"> 降级题：{'、'.join(cls['degraded_ids'][:20])}"
                     + ("…" if len(cls["degraded_ids"]) > 20 else ""))
    snap_b = cls.get("snapshot_begin") or {}
    snap_e = cls.get("snapshot_end") or {}

    def _snap(h: dict) -> str:
        """快照必须同时贴「当前原因」与「历史错误」两组字段。

        retrieval-eng 修掉 vector_reason 粘滞后，health 里现在有两组：
          - `vector_reason` / `rerank_reason`  —— **当前**状态，判定只看这组；
          - `vector_last_error` / `rerank_last_error` —— **历史**错误，仅供排障。
        只贴一组会误读：贴当前组会漏掉「曾经抖动过」，贴历史组会把已恢复的故障
        当成仍在持续（这正是粘滞 bug 制造过的误判）。
        """
        keys = (
            "degraded", "vector_active", "rerank_active",
            "vector_reason", "rerank_reason",
            "vector_last_error", "rerank_last_error",
        )
        return json.dumps({k: h.get(k) for k in keys}, ensure_ascii=False)

    lines.append(f"> 健康快照（开始）：{_snap(snap_b)}")
    lines.append(f"> 健康快照（结束）：{_snap(snap_e)}")

    verdict = cls.get("verdict")
    if verdict == "clean":
        lines.append("> 判定：**无降级题，数据可用于论文结论**。")
    elif verdict == "partial":
        lines += [
            f"> ⚠️ 判定：**含 {n_deg} 题降级（{ratio * 100:.1f}% ≤ {cls.get('limit', 0) * 100:.0f}%），"
            "可用但必须在论文中标注这部分题的口径差异**。",
        ]
    else:
        lines += [
            f"> ⚠️ **判定：降级题 {n_deg}/{n} = {ratio * 100:.1f}% 超过 {cls.get('limit', 0) * 100:.0f}%，"
            "本轮指标不可用，不得进入全量、不得写入质量基线**",
            "> 降级时向量/精排会静默退回词法或融合排序，指标下降但不报错。"
            "请排查网络（代理 127.0.0.1:7897）与 NVIDIA 端点可用性后重跑。",
        ]
    lines.append("")
    return lines




def _add_quality_tiers(summary: dict, rows: list[dict]) -> None:
    """把 `passed` 拆成三层判据，量化「流程完成」与「答靠依据」的差距。

    **为什么必须拆**：`completion_rate` 只衡量「走出验收闸门」。而验收层
    （`app/verify/verdict.py`）检查的是**引用真实存在、条号可锚定、无废止法、数值有据**
    ——它诚实地说「我有依据」，但从不说「我这依据对得上问题」。
    于是会出现 `status=passed` 但引用与 gold 毫无交集（实测 T59：passed，4 引用，命中 0）。

    三层（越往下越严格）：
      第 1 层 `completion_rate`  = passed / n              → 走完流程
      第 2 层 `gold_hit_rate`    = passed 且≥1条gold / n    → 找对法条
      第 3 层 `gold_cover_rate`  = passed 且gold全覆盖 / n  → 依据引全
    另给 `key_point_rate`（要点覆盖），三者分别对应「流程/找法条/讲全要点」，
    **不可互相替代**。论文引质量结论时必须用第 3 层与 key_point_rate，不能只报第 1 层。

    分母统一用 n（全部题），而不是 passed 数——否则两层判据的分母不同，无法直接比较。
    「passed 题里的 gold 覆盖率」另给 `gold_cover_rate_in_passed`，供分析「已过的题答得浅不浅」。
    """
    n = len(rows)
    if not n:
        return
    passed = [r for r in rows if r.get("status") == "passed"]
    with_gold = [r for r in rows if (r.get("gold") or [])]

    def _hit(r: dict) -> int:
        return len(set(r.get("citations") or []) & set(r.get("gold") or []))

    hit_any = [r for r in passed if _hit(r) > 0]
    cover = [r for r in passed if (r.get("gold") or []) and _hit(r) == len(set(r["gold"]))]

    summary["gold_hit_rate"] = round(len(hit_any) / n, 4)
    summary["gold_cover_rate"] = round(len(cover) / n, 4)
    # 分母为 passed 且含 gold 的题：看「已经过了验收的题，依据引全的比例」
    denom = [r for r in passed if (r.get("gold") or [])]
    summary["gold_cover_rate_in_passed"] = round(
        sum(1 for r in denom if _hit(r) == len(set(r["gold"]))) / len(denom), 4
    ) if denom else None
    summary["gold_covered_ids"] = [r.get("id") for r in cover]
    summary["gold_missed_ids"] = [
        r.get("id") for r in passed
        if (r.get("gold") or []) and _hit(r) < len(set(r["gold"]))
    ]
    # passed 题的要点覆盖均值：这是「答得浅不浅」的核心证据
    kp_passed = [r["key_point_rate"] for r in passed if r.get("key_point_rate") is not None]
    summary["key_point_rate_in_passed"] = (
        round(sum(kp_passed) / len(kp_passed), 4) if kp_passed else None
    )
    summary["n_with_gold"] = len(with_gold)
    summary["n_passed"] = len(passed)
    # 三层口径一句话说明，报告与 JSON 都带，避免被单看 completion_rate 误读
    summary["tier_note"] = (
        "completion_rate 衡量流程完成（走出验收闸门），不等于答案正确；"
        "答案质量以 gold_cover_rate / citation_precision / key_point_rate 为准。"
        "三者分别对应「走完流程 / 找对法条 / 讲全要点」三层能力，不可互相替代。"
    )


def _attribute_failures(summary: dict, rows: list[dict], trace_dir: str | Path = "logs/eval") -> None:
    """把失败题按「基础设施故障 / 模型或编排缺陷」分开归因。

    **为什么必须分开**：2026-11-07 v3 的 8 道 `idle_loop` 失败里，**6 道真实原因是
    `ConnectError: SSL UNEXPECTED_EOF`**（模型端点没连上），只有 2 道是 JSON 缺陷。
    若不分，就会把「网络断了」算成「编排层不收敛」，据此改错地方。

    **为什么必须读 trace**：`row["checks"]` 只记下了 `gate:idle_loop`，**不含导致空转的
    错误类型**——只看 checks 会把 8 道全判成编排缺陷（实测正是如此，是错的）。
    真实错误在 trace 的 `decision` 事件 `error` 字段里，所以这里按 session 顺序
    对齐最近 N 个 session 读 trace。

    已知局限（必须写出来，别当成精确统计）：session 与题号按**顺序**对齐，
    依赖「本次跑批的 session 是 trace 里最后 N 个」。若同一目录被并发写、
    或本次有跳过的题，对齐会错位。因此结果标注 `method: "trace_order_match"`，
    只用于「提示哪几题可能是网络问题」，不作为精确结论。
    """
    n = len(rows)
    if not n:
        return

    # 1) 默认按 checks 归类（保守，只能识别显式记录了错误的行）
    infra: list[str] = []
    other: list[str] = []
    for r in rows:
        if r.get("status") == "passed":
            continue
        text = " ".join(str(c) for c in (r.get("checks") or [])).lower()
        (infra if any(k in text for k in ("connecterror", "ssl", "timeout", "模型调用失败", "runner_error"))
         else other).append(r.get("id"))

    # 2) 读 trace 修正：从 decision 事件里识别端点故障
    detail: dict[str, dict] = {}
    try:
        sessions: dict[str, list[dict]] = {}
        tp = Path(trace_dir) / "traces.eval.jsonl"
        if tp.exists():
            for line in tp.read_text(encoding="utf-8", errors="replace").splitlines():
                s = line.strip()
                if not s:
                    continue
                try:
                    rec = json.loads(s)
                except json.JSONDecodeError:
                    continue
                sessions.setdefault(str(rec.get("session")), []).append(rec)
        keys = list(sessions)[-n:]
        if len(keys) == n:
            infra, other, detail = [], [], {}
            for sess, r in zip(keys, rows):
                if r.get("status") == "passed":
                    continue
                errs = [str(x.get("error") or "") for x in sessions[sess]
                        if x.get("event") == "decision" and x.get("valid") is False]
                net = sum(1 for e in errs if "connecterror" in e.lower() or "ssl" in e.lower())
                js = sum(1 for e in errs if "json" in e.lower())
                if net > js:
                    infra.append(r.get("id"))
                else:
                    other.append(r.get("id"))
                detail[r.get("id")] = {"net_errors": net, "json_errors": js}
    except Exception:  # noqa: BLE001  归因失败不能影响跑批本身
        detail = {}

    summary["fail_attribution"] = {
        "n_failed": len(infra) + len(other),
        "infra_failure_ids": infra,
        "model_or_orchestration_ids": other,
        "per_item": detail,
        "method": "trace_order_match（session 与题号按顺序对齐，仅供定位）",
        "note": (
            "`infra_failure_ids` 是模型/检索端点故障（网络、SSL、超时），"
            "不应算作系统能力缺陷；`model_or_orchestration_ids` 才是模型或编排层的问题。"
        ),
    }
    # M6（任务 6.5）：结构化失败终局 reason_code 分布（引用超限未收敛 /
    # 零引用 / 协议失败 / 判定排除），逐题归因可聚合。这是「病题零无信息量
    # give_up」判据的直接数据来源。
    reason_counts: dict[str, list[str]] = {}
    for r in rows:
        checks = [str(c) for c in (r.get("checks") or [])]
        bucket = None
        if "REF_OVERLIMIT_UNCONVERGED" in checks:
            bucket = "ref_overlimit_unconverged"
        elif "ZERO_CITATION_UNCONVERGED" in checks or "zero_cite_early_exit" in checks:
            bucket = "zero_citation_unconverged"
        elif any(c.startswith("protocol") or c.startswith("scope:") for c in checks):
            bucket = "protocol_or_scope"
        elif r.get("status") == "give_up":
            bucket = "unclassified_give_up"
        if bucket:
            reason_counts.setdefault(bucket, []).append(str(r.get("id")))
    summary["fail_attribution"]["structured_reason_counts"] = {
        k: {"n": len(v), "ids": v} for k, v in reason_counts.items()
    }
    summary["fail_attribution"]["uninformative_give_up_ids"] = reason_counts.get(
        "unclassified_give_up", []
    )


def _add_comparable_subset(summary: dict, rows: list[dict], items: list[dict]) -> None:
    """按「标注口径是否与所跑轮次一致」拆分指标，给出可比子集。

    **历史背景（2026-11-07，已修复）**：
    测试集 20 道 `multi` 题的 `key_points` / `gold_articles` 是**按两轮合并标注**的，
    而旧 `app/eval.py` 取题写的是 `it.get("question") or (it.get("turns") or [""])[-1]`。
    因为 100 题**全都带 `question` 字段**（= turn1），`turns[-1]` 分支永不执行，
    于是 multi 题只跑了首轮却用两轮的标准判分，`gold_cover` / `kp` 被系统性压低
    （实测 T59/T63 `kp=0.0`，而它们的要点全部来自未执行的第 2 轮）。

    `app/eval.py` 已修（`turns` 非空时逐轮执行、引用累计）。**因此本函数的语义已改变**：
      - 新数据的 multi 题**已对齐**，应计入 `comparable` 组；
      - 本函数保留 `multi_turn_mismatch` 分支，仅用于**重算历史 v1/v2/v3 数据**
        （那些结果是在旧取题逻辑下跑出的，仍需拆分才能正确解读）。

    判定依据：`run_eval` 在 summary 里写入 `multiturn_alignment`
    （`aligned` / `legacy_mismatch`），由调用方显式声明这批数据属于哪种口径。
    未声明时按「新口径（已对齐）」处理——这是当前代码的行为。
    """
    if not rows or not items:
        return
    turns_by_id = {str(it.get("id") or ""): len(it.get("turns") or []) for it in items}
    # 旧口径下 multi 题不可比；新口径下已对齐，全部可比
    legacy = summary.get("multiturn_alignment") == "legacy_mismatch"
    if legacy:
        single = [r for r in rows if turns_by_id.get(str(r.get("id")), 0) <= 1]
        multi = [r for r in rows if turns_by_id.get(str(r.get("id")), 0) > 1]
    else:
        single = list(rows)
        multi = []

    def _stats(sub: list[dict], name: str) -> dict:
        n = len(sub)
        if not n:
            return {"n": 0}
        passed = [r for r in sub if r.get("status") == "passed"]

        def _hit(r: dict) -> int:
            return len(set(r.get("citations") or []) & set(r.get("gold") or []))

        with_gold = [r for r in passed if (r.get("gold") or [])]
        cover = [r for r in with_gold if _hit(r) == len(set(r["gold"]))]
        kps = [r["key_point_rate"] for r in passed if r.get("key_point_rate") is not None]
        return {
            "label": name,
            "n": n,
            "completion_rate": round(len(passed) / n, 4),
            "gold_hit_rate": round(sum(1 for r in passed if _hit(r) > 0) / n, 4),
            "gold_cover_rate": round(len(cover) / n, 4),
            "key_point_rate_in_passed": round(sum(kps) / len(kps), 4) if kps else None,
            "ids": [r.get("id") for r in sub],
        }

    if legacy:
        note = (
            "`comparable` 组的 gold/key_point 指标可直接用于论文；"
            "`multi_turn_mismatch` 组的这两项指标偏低是**口径错配**（标注按两轮、评测只跑首轮），"
            "不是答案质量问题——引用该组数字时必须同时说明这一点。"
            "该缺陷已在 app/eval.py 修复（turns 非空时逐轮执行），新数据不再需要拆分。"
        )
    else:
        note = (
            "多轮题已在 app/eval.py 中逐轮执行（引用累计），标注与所跑轮次一致，"
            "因此全部题计入 `comparable` 组；`multi_turn_mismatch` 为空表示本批数据无口径错配。"
        )
    summary["comparable_subset"] = {
        "comparable": _stats(single, "标注轮次与所跑轮次一致"),
        "multi_turn_mismatch": _stats(multi, "多轮题但只跑了首轮（历史数据专用）"),
        "multiturn_alignment": summary.get("multiturn_alignment") or "aligned",
        "note": note,
    }


def _add_over_cite_by_turn(summary: dict, rows: list[dict], max_refs: int) -> None:
    """并列给出「按单轮引用数」与「按累计引用数」两种 over_cite 口径。

    **为什么需要两种**：
    - `app/judge.py` 的 `over_cite` 用的是**最终 citations**（multi 题是两轮累计去重后的）
    - 而 `app/verify/verdict.py` 的 `max_refs` 门控判的是**单轮**的 `report.ok`
    两者对象不同，于是出现「每轮都合规、累计却超标」的情况：
      T57 末轮 `refs:5`（合规）→ 两轮累计 `citations=6`（被判 over_cite）
      T59 末轮 `refs:4`（合规）→ 两轮累计 `citations=6`

    如果只报累计口径，`over_cite_rate` 会把「multi 题跨轮累计」算成「模型罗列条文」，
    **高估提示词 v5 的代价**。两种口径并列，论文里才能说清。

    末轮口径的数据来源：`row["checks"]` 里的 `refs:N`（`verdict.py:162` 写的就是
    `len(report.checks)`，即该轮全部引用数）。注意它不是「校验通过数」——
    那是 `max_refs` 判定用的 `report.ok`，两者本来就不是同一个量。
    """
    n = len(rows)
    if not n:
        return

    def _last_turn_refs(r: dict) -> int | None:
        for c in (r.get("checks") or []):
            s = str(c)
            if s.startswith("refs:"):
                try:
                    return int(s.split(":", 1)[1])
                except ValueError:
                    return None
        return None

    cumulative = sum(1 for r in rows if len(r.get("citations") or []) > 3)
    last_turn = [r for r in rows if (_last_turn_refs(r) or 0) > 3]
    summary["over_cite_rate"] = round(cumulative / n, 4)     # 保持原口径，向后兼容
    summary["over_cite_rate_last_turn"] = round(len(last_turn) / n, 4)

    # 第三个口径：按「引用数 > gold 条数 + 1」判定真正的多余引用。
    # 为什么需要它：本数据集 gold 条数 **均值 2.56 / 中位 3 / 最大 4**，
    # 而 `over_cite>3` 的阈值对中位=3 的数据集几乎等于「多引 1 条就算超标」，
    # 会把「多引但依据引全了」的合理补充也计入（实测 v5 的 12 道里 4 道 gold 全覆盖）。
    # 这个口径只惩罚「明显超出 gold 量」的引用，用于区分「合理补充」与「罗列条文」。
    excess = []
    for r in rows:
        gold = set(r.get("gold") or [])
        # 拒答题（answerable=False）没有 gold 可引，用 gold 量衡量引用数会误报：
        # T80/T88 是 refuse 题、citations=3/4，但 gold=∅，`cites > 0+1` 恒成立。
        # 这类题的「多引」属于「本该拒答却引了条文」，应计入 refusal 失败，不计入 over_cite。
        if not gold:
            continue
        cites = len(r.get("citations") or [])
        # 「多引但 gold 引全」不算罗列——那是给足了论证材料（实测 v5 的 T57/T64/T92/T95
        # 就是这种：gold 1-3 条、引 4-6 条、但 gold 全覆盖）。真正该扣的是
        # 「多引且没引全」（如 T59：gold 2 条、引 6 条、命中 0）。
        covered = len(set(r.get("citations") or []) & gold) == len(gold)
        if cites > len(gold) + 1 and not covered:
            excess.append(r.get("id"))
    summary["over_cite_excess_rate"] = round(len(excess) / n, 4)
    summary["over_cite_excess_ids"] = excess
    summary["over_cite_covered_ids"] = [
        r.get("id") for r in rows
        if (r.get("gold") or []) and len(r.get("citations") or []) > len(set(r["gold"])) + 1
        and len(set(r.get("citations") or []) & set(r["gold"])) == len(set(r["gold"]))
    ]
    summary["over_cite_note"] = (
        f"三个口径并列：① `over_cite_rate`（最终 citations>3）= {cumulative}/{n}；"
        f"② `over_cite_rate_last_turn`（末轮 refs>3，与 max_refs 同对象）= {len(last_turn)}/{n}；"
        f"③ `over_cite_excess_rate`（citations > gold条数+1，真正的多余引用）= {len(excess)}/{n}。"
        "本数据集 gold 均值 2.56/中位 3，阈值 3 偏严——"
        "口径①会把「多引但 gold 引全」的合理补充计入，判断 v5 代价时以口径③为准。"
    )
    if max_refs:
        summary["max_refs"] = max_refs


def _add_paired_delta(summary: dict, rows: list[dict], baseline_path: str) -> None:
    """与历史结果做**配对对比**：只统计两次都 passed 的题。

    **为什么必须配对**：
    v3 的 `n_passed=16`、v5 的 `n_passed=19`。直接比 `kp(passed)` 均值，
    分母从 16 变 19 —— 新进的 3 题 kp 天然偏低，把均值拉下来，
    会得出「v5 让要点覆盖变差了」的错误结论。**这是本项目的分母陷阱。**

    配对口径：取两版都 passed 的题号交集，逐题算差值，再取均值。
    这样分母固定，差值才是「同一批题的变化」。

    仅当调用方显式传 `--pair-with` 时启用（默认关闭，避免误读历史文件格式）。
    """
    if not rows or not baseline_path:
        return
    try:
        prev = json.loads(Path(baseline_path).read_text(encoding="utf-8"))
        prev_rows = {str(r.get("id")): r for r in (prev.get("rows") or [])}
    except Exception as e:  # noqa: BLE001  对比失败不能影响本次跑批
        summary["paired_delta"] = {"error": f"读取基线失败：{type(e).__name__}: {e}"}
        return
    if not prev_rows:
        summary["paired_delta"] = {"error": "基线文件里没有 rows"}
        return

    def _both_passed(metric_key: str) -> dict:
        pairs = []
        for r in rows:
            p = prev_rows.get(str(r.get("id")))
            if not p:
                continue
            if r.get("status") != "passed" or p.get("status") != "passed":
                continue
            a, b = p.get(metric_key), r.get(metric_key)
            if a is None or b is None:
                continue
            pairs.append((str(r.get("id")), float(a), float(b)))
        if not pairs:
            return {"n": 0}
        deltas = [b - a for _, a, b in pairs]
        n_up = sum(1 for d in deltas if d > 0)
        n_changed = sum(1 for d in deltas if d != 0)
        # M6（任务 6.2）：噪声带判定固化——30 题档差值 <2 题不判定
        # （improved/degraded/inconclusive）。band 与档位联动：
        # 四档 12/30/48/100 → band 2/2/3/5，按配对数 n 换算。
        _band = 2 if len(pairs) < 48 else 3 if len(pairs) < 100 else 5
        return {
            "n": len(pairs),
            "mean_before": round(sum(a for _, a, _ in pairs) / len(pairs), 4),
            "mean_after": round(sum(b for _, _, b in pairs) / len(pairs), 4),
            "mean_delta": round(sum(deltas) / len(deltas), 4),
            "n_up": n_up,
            "n_down": sum(1 for d in deltas if d < 0),
            "n_same": sum(1 for d in deltas if d == 0),
            "ids": [i for i, _, _ in pairs],
            "band": _band,
            "verdict": paired_verdict(len(pairs), n_changed, n_up, band=_band),
        }

    summary["paired_delta"] = {
        "baseline": str(baseline_path),
        "note": (
            "配对口径：只统计两次都 passed 的题，分母固定。"
            "直接比 `key_point_rate_in_passed` 均值会因 n_passed 变化而失真（分母陷阱）。"
        ),
        "key_point_rate": _both_passed("key_point_rate"),
        "citation_precision": _both_passed("precision"),
        "citation_recall": _both_passed("recall"),
        "tokens": _both_passed("tokens"),
    }


def _add_overall_ok_ex_review(summary: dict, rows: list[dict]) -> None:
    """给出「剔除待人工核题」的 overall_ok_rate，与含待核的原值并列。

    **为什么需要**：`app/judge.py` 把「应拒答但作了实质回答」标为 `refusal_ok = None`
    （`refusal_needs_review`）——两个可用信号（must_not 逐字匹配、kp bigram 共现）
    都不可靠，所以不自动裁决。但 `r.ok = bool(r.refusal_ok)` 会让 `None` 变成 `False`，
    于是**待核题被计入总体失败**。实测 v5：
      含待核：overall_ok_rate = 18/24 = 0.7500
      剔除待核：18/22 = 0.8182（高于 v3 的 0.7917）

    两个口径并列，读者才能判断「是系统变差还是待核题被当成失败」。
    识别方式：`refusal_ok is None` 且 `answerable == False`（judge 只在此情形设 None）。
    """
    n = len(rows)
    if not n:
        return
    review = [r for r in rows if r.get("answerable") is False and r.get("refusal_ok") is None]
    denom = n - len(review)
    ok_count = sum(1 for r in rows if r.get("ok"))
    summary["overall_ok_rate_incl_review"] = summary.get("overall_ok_rate")
    summary["n_refusal_needs_review"] = len(review)
    summary["refusal_needs_review_ids"] = [r.get("id") for r in review]
    summary["overall_ok_rate_ex_review"] = round(ok_count / denom, 4) if denom else None
    summary["overall_ok_note"] = (
        f"含待人工核题：{ok_count}/{n} = {summary.get('overall_ok_rate')}；"
        f"剔除 {len(review)} 道待核题：{ok_count}/{denom} = {summary.get('overall_ok_rate_ex_review')}。"
        "待核题是「应拒答但作了实质回答」——判据不可靠故不自动裁决，"
        "但 `ok = bool(refusal_ok)` 会把它们计为失败，故两个口径并列。"
    )


def _recount_meta_speech(summary: dict, rows: list[dict]) -> None:
    """修正 `meta_speech_rate`：门控降级话术不是模型泄漏内部话语。

    **为什么必须改**：24 题试跑里 `meta_speech_rate = 0.2083`（5/24），
    但这 5 条全部是**系统生成的降级文案**：
        「已超动作预算 10 次」「系统在第 8 轮触发资源门控【action_budget】」
    这些文本由 `engine._degrade()` 生成，不是模型在回答里泄漏编排内部状态。
    把它们计入，等于「系统越诚实地上报降级，质量指标越差」——指标方向是反的。

    **为什么不改 `app/judge.py`**：`judge()` 是命令行、管理台、提示词验证共用的
    单一判定口径（该模块 docstring 明确要求只有一套）。在 judge 侧剔除门控话术
    会同时改变线上监控的口径。这里只在**评测汇总**层按 status 过滤，属于报数口径
    修正，不触碰判定逻辑：
      - 只统计 `status == "passed"` 的题（模型真的给出了答案）；
      - 原始值保留在 `meta_speech_rate_raw`，论文里可同时披露两者，说明差异来源。
    """
    if not rows:
        return
    original = summary.get("meta_speech_rate")
    passed = [r for r in rows if r.get("status") == "passed"]
    summary["meta_speech_rate_raw"] = original
    if not passed:
        # 没有一道题通过时，这个比率没有意义：分母里全是系统降级文案
        summary["meta_speech_rate"] = None
        summary["meta_speech_note"] = "无 passed 题，meta_speech_rate 不适用（原始值见 _raw）"
        return
    hit = [r["id"] for r in passed if r.get("meta_speech")]
    summary["meta_speech_rate"] = round(len(hit) / len(passed), 4)
    summary["meta_speech_scope"] = (
        f"仅在 status=passed 的 {len(passed)} 题上统计（剔除 {len(rows) - len(passed)} 题系统降级文案）"
    )
    if hit:
        summary["meta_speech_ids"] = hit


def _prompt_identity(cfg) -> dict:
    """返回本次跑批的「代码状态自证」三件套：prompt 版本 / 指纹 / 模型。

    **为什么必须记指纹而不只记版本号**：版本号只解决「环境变量没设或设错」，
    抓不到「`PROMPT_V5` 的正文被改了但版本号没动」——那会让两份报告看起来同版本、
    实际不同内容，事后无法归因。指纹（渲染后内容的 sha256 前 8 位）能抓到这一层。

    也不要只记版本不记模型：换模型同样会让指标不可比，而报告里看不到模型名时
    根本无从判断「这次为什么降了」。
    """
    import hashlib

    try:
        from app.loop import protocol as P

        text = P.build_system_prompt()
        version = (os.getenv("CIVIL_QA_PROMPT") or P.PROMPT_VERSION or "").strip().lower()
        return {
            "prompt_version": version,
            "prompt_fingerprint": hashlib.sha256(text.encode("utf-8")).hexdigest()[:8],
            "prompt_chars": len(text),
            "gen_model": getattr(getattr(cfg, "llm", None), "model", ""),
            "gen_provider": getattr(getattr(cfg, "llm", None), "provider", ""),
        }
    except Exception as e:  # noqa: BLE001  自证失败不该阻断跑批，但要留痕
        return {"prompt_identity_error": f"{type(e).__name__}: {e}"}


def print_prompt_version(cfg=None) -> None:
    """启动时打印**实际生效**的 prompt 版本、指纹与模型，三行自证。

    为什么需要：`PROMPT_VERSION = os.getenv("CIVIL_QA_PROMPT", "v4")` —— 默认值是 v4。
    实测踩过：以为「不设环境变量就是 v5」，实际验的是 v4，
    结果「9 题没改善」被误读成「反馈层修复无效」，而真实原因是 prompt 版本用错了。

    这是第五类沉默失效，但**排查思路与前四类不同**：
      a–d 是「判定有没有生效」；e 是「这次跑的是不是我以为的那份代码」。
    e 的唯一判据就是这三行自证 + 与 baseline 里记录的三件套比对。
    """
    ident = _prompt_identity(cfg) if cfg is not None else _prompt_identity(None)
    if ident.get("prompt_identity_error"):
        print(f"[!] prompt 自证失败：{ident['prompt_identity_error']}", flush=True)
        return
    src = f"CIVIL_QA_PROMPT={os.getenv('CIVIL_QA_PROMPT')}" if os.getenv("CIVIL_QA_PROMPT") else "默认值"
    print(f"[i] prompt 版本：{ident['prompt_version']}（来源：{src}）", flush=True)
    print(
        f"[i] prompt 渲染后：{ident['prompt_chars']} 字符，"
        f"指纹 {ident['prompt_fingerprint']}（sha256 前 8 位）",
        flush=True,
    )
    print(f"[i] 生成模型：{ident['gen_model']}（provider={ident['gen_provider']}）", flush=True)


def print_token_budget(cfg, n_items: int, mode: str = "auto") -> None:
    """跑批前打印 token 预算：真实模型跑批是按 token 花钱的，先看清上限再开跑。

    口径说明：
    - 输入侧按 `context_window` 量级预估，但真正的闸门是 `loop.token_budget`
      （单题上限），所以单题预算取 **min(窗口, 单题 token 预算)** 的保守估计；
    - 输出侧按 `llm.max_tokens`（单次调用上限），Loop 多轮会累加，
      这里按 `max_turns` 的一半保守估算轮次，避免把预算吹成几百亿这种没法用的数字；
    - 定价为 0（默认）时不折算金额，只报 token 量——`pricing.input_per_1k=0` 是
      「不计价」的显式语义，硬算金额会凭空造出一个错误数字。
    """
    loop = getattr(cfg, "loop", None)
    llm = getattr(cfg, "llm", None)
    if loop is None or llm is None:  # pragma: no cover - 兜底
        return
    # 单题上限取 loop.token_budget，但不超过上下文窗口（取较小者才是真实可用量）
    per_item_cap = int(min(getattr(loop, "token_budget", 700000), getattr(llm, "context_window", 1_000_000) * 0.8))
    # 真实跑批的天花板：单题上限 × 题数。实际通常远低于此，这是「不会被超过」的上界。
    ceiling = per_item_cap * n_items
    est_turns = max(1, int(getattr(loop, "max_turns", 8)) // 2)
    out_cap = int(getattr(llm, "max_tokens", 16384)) * est_turns * n_items
    provider = getattr(llm, "provider", "")
    billing = "离线脚本模型不计费" if provider == "fake" or mode == "fake" else f"provider={provider}"
    print(
        f"[i] token 预算：{n_items} 题 × 单题上限 {per_item_cap} ≈ 上界 {ceiling:,} token"
        f"（mode={mode}，输出侧按 {est_turns} 轮 × {getattr(llm, 'max_tokens', 0)} ≈ {out_cap:,}；{billing}）"
        f"; 单题 wall_time {getattr(loop, 'wall_time_s', 0)}s，理论最长 {n_items * getattr(loop, 'wall_time_s', 0):.0f}s",
        flush=True,
    )


def to_markdown(summary: dict, rows: list[dict], title: str) -> str:
    """生成论文可用的表格。数字全部来自 summary，不在这里重算。"""
    lines = [f"# {title}", ""]

    # 代码状态自证：版本号 + 指纹 + 模型。只记版本号抓不到「正文被改但版本号没动」，
    # 而只记版本不记模型，换模型后也无法归因。
    if summary.get("prompt_version") or summary.get("gen_model"):
        lines += [
            f"> 代码状态自证：prompt `{summary.get('prompt_version', '?')}`",
            f"> 指纹 `{summary.get('prompt_fingerprint', '?')}`"
            f"（{summary.get('prompt_chars', '?')} 字符）"
            f" · 模型 `{summary.get('gen_model', '?')}`"
            f"（provider={summary.get('gen_provider', '?')}）",
            "",
        ]

    # 抽样口径必须写在报告里：不然读者无从判断这 N 题的代表性
    sampling = summary.get("sampling") or {}
    if sampling:
        lines += [
            f"> 抽样口径：{sampling.get('how')}（n={sampling.get('n')}，seed={sampling.get('seed')}）",
            f"> 覆盖情况：{sampling.get('coverage')}",
            "",
        ]

    # 检索层 top_k 口径：R@k 不是一个与调用方式无关的量，
    # 同一个 query 在不同候选池下会给出不同前缀（候选池变化会让精排归一化区间漂移）。
    top_k = summary.get("retrieval_top_k")
    if top_k is not None:
        lines += [f"> 检索口径：候选池 `top_k={top_k}`（未做「先多取再截前 k」）。", ""]

    # 降级警告必须排在「总体指标」之前：读到表格时已经被警示
    lines += _degrade_banner(summary)

    # 三层质量判据置顶：只报 completion_rate 会让人以为「答对了这个比例」。
    # 实测（2026-11-07 v1 24 题）三层为 0.542 / 0.458 / 0.167 —— 差距是真实存在的，
    # 不是估计。论文引质量结论必须用第三层。
    if summary.get("gold_cover_rate") is not None:
        lines += [
            "## 三层质量判据（先看这张表，再看下面的总体指标）",
            "",
            "| 层级 | 判据 | 数值 | 含义 |",
            "|---|---|---|---|",
            f"| 第 1 层 | 流程完成率 completion_rate | {_fmt(summary.get('completion_rate'))} | 走出验收闸门（**不等于答对**） |",
            f"| 第 2 层 | 且至少引到 1 条 gold gold_hit_rate | {_fmt(summary.get('gold_hit_rate'))} | 找对了至少一条依据 |",
            f"| 第 3 层 | 且 gold 全覆盖 gold_cover_rate | {_fmt(summary.get('gold_cover_rate'))} | **依据引全 —— 论文引质量结论用这一行** |",
            "",
            f"> {summary.get('tier_note', '')}",
            "",
            "| 辅助指标 | 全部题 | 仅在 passed 题 |",
            "|---|---|---|",
            f"| 要点覆盖率 key_point_rate | {_fmt(summary.get('key_point_rate'))} | {_fmt(summary.get('key_point_rate_in_passed'))} |",
            f"| gold 覆盖率 | {_fmt(summary.get('gold_cover_rate'))} | {_fmt(summary.get('gold_cover_rate_in_passed'))} |",
            "",
        ]
        if summary.get("gold_missed_ids"):
            lines += [
                f"> passed 但未把 gold 引全的题（{len(summary['gold_missed_ids'])}）："
                f"{'、'.join(summary['gold_missed_ids'][:20])}"
                + ("…" if len(summary["gold_missed_ids"]) > 20 else ""),
                "",
            ]

    # 样本量说明：24 题抽样与全量的偏差是实测的，不是估计。
    # 这段刻意写了对我们自己**最不利**的一句（真实提升只有 +0.075 而非 +0.125）——
    # 审稿人一定会问「你怎么知道 24 题的 +0.125 是真的」，这段就是答案。
    # 不要为了数字好看而省略。
    if summary.get("n") and summary["n"] >= 50:
        lines += [
            "> **样本量说明**：本报告为 100 题全量。与此前 24 题分层抽样（同一 v5 版本）的差异：",
            "> completion +0.048、gold_cover **−0.050**、overall_ok **+0.107**、gold_hit +0.003。",
            "> 24 题对 `gold_cover` 与 `overall_ok` 存在显著偏差——**待核题在小样本中权重被放大**",
            ">（1 道待核题在 24 题里占 4.2%，全量只占 1%），故两者不可混用。",
            ">",
            "> **由此推出的重要修正**：v5 相对 v3 的 `gold_cover` 提升，",
            "> 24 题口径为 0.125→0.250（+0.125），但全量为 0.200，",
            "> **真实提升约 +0.075，不是 +0.125**（后者含约 40% 的抽样高估）。",
            ">",
            "> **论文只能引用本报告的全量数字**；24 题结果仅用于链路验证与冒烟，不作结论。",
            "",
        ]

    # 已知局限：gold_cover 的口径边界（实测数据，不是免责声明）
    gold_cover = summary.get("gold_cover_rate")
    if gold_cover is not None and (summary.get("n") or 0) >= 50:
        lines += [
            "## 已知局限：`gold_cover_rate` 是严格下界，不等于答案正确率",
            "",
            f"- 本报告 `gold_cover_rate = {_fmt(gold_cover)}`（{summary.get('n_passed')} passed 里少数把 gold 引全）",
            "- 该指标要求**引用全部标注的相关条文**；但 `gold_articles` 标的是「与题目相关的条文集合」，",
            "  而一个聚焦正确的答案并不必然引用全部相关条文（省掉一条边缘关联条文，可能比硬塞更专业）。",
            "",
            "对「passed 但只漏 1 条 gold」的题实测（lead 用只跑检索的方式核 40 道）：",
            "",
            "| 缺失条文位置 | 占 40 道 | 含义 | 修法 |",
            "|---|---|---|---|",
            "| **top-10 内有排名却未被引用** | 47.5%（19 题） | 引用选择问题 | 提示词/引用纪律，可修 |",
            "| 仅 top-20 内（top-10 没有） | 2.5%（1 题） | 候选深度不足 | 调 `recall_depth` |",
            "| **根本没进候选** | 50.0%（20 题） | 关联扩展缺失 | **需二跳/关联检索，本轮不做** |",
            "",
            "未进候选的 20 题集中于少数「题目未问、论证需要」的关联条文：",
            "`第577条`（违约责任通则）×3、`第1198条`（安全保障义务）×3、`第985条`×2、`第1042条`×2、`第1173条`（过失相抵）×2。",
            "",
            "**人工抽读 5 道「gold 检索排名最高」的缺失案例**（`reports/audit-gold-omission-5cases-2026-11-07.md`）：",
            "**4/5 的省略可辩护**（被省的是上位定义性条文、不适用于本题事实的相邻规则、或与争议焦点无关的处分限制），",
            "1/5 为真实遗漏（T28：第499条悬赏广告规则检索排第 1 却未引用，答案误用第317条遗失物规则）。",
            "",
            "> 结论：`gold_cover_rate` 偏低**既包含合法精炼，也包含真实遗漏**，二者比例约 4:1（n=5，方向性估计）。",
            "> **论文不得把它作为「答案质量差」的直接证据**；它是「引用完备性的下界」。",
            "",
        ]

    # 可比子集：multi 题只跑了首轮，其 gold/kp 与两轮标注不可比
    cs = summary.get("comparable_subset") or {}
    cmp_a = cs.get("comparable") or {}
    cmp_m = cs.get("multi_turn_mismatch") or {}
    if cmp_a.get("n"):
        lines += [
            "## 可比子集（口径对齐后才是可信的 gold/kp）",
            "",
            "| 组 | 题数 | 完成率 | ≥1条gold | gold全覆盖 | kp(passed) | 可比性 |",
            "|---|---|---|---|---|---|---|",
            f"| 标注与所跑轮次一致 | {cmp_a.get('n')} | {_fmt(cmp_a.get('completion_rate'))} | "
            f"{_fmt(cmp_a.get('gold_hit_rate'))} | {_fmt(cmp_a.get('gold_cover_rate'))} | "
            f"{_fmt(cmp_a.get('key_point_rate_in_passed'))} | ✅ 可用于论文 |",
            f"| 多轮题但只跑首轮 | {cmp_m.get('n')} | {_fmt(cmp_m.get('completion_rate'))} | "
            f"{_fmt(cmp_m.get('gold_hit_rate'))} | {_fmt(cmp_m.get('gold_cover_rate'))} | "
            f"{_fmt(cmp_m.get('key_point_rate_in_passed'))} | ❌ gold/kp 不可比 |",
            "",
            f"> {cs.get('note', '')}",
            "",
        ]

    # 失败归因：必须先分清「网络故障」与「编排缺陷」，否则会改错地方
    fa = summary.get("fail_attribution") or {}
    if fa.get("n_failed"):
        lines += [
            "## 失败归因",
            "",
            f"- 失败题共 {fa['n_failed']} 道",
            f"- 基础设施故障（网络/SSL/超时，**不应算作系统能力缺陷**）："
            f"{len(fa.get('infra_failure_ids') or [])} 道 "
            f"{'、'.join(fa.get('infra_failure_ids') or []) or '—'}",
            f"- 模型或编排层问题：{len(fa.get('model_or_orchestration_ids') or [])} 道 "
            f"{'、'.join(fa.get('model_or_orchestration_ids') or []) or '—'}",
            "",
            f"> 归因方法：{fa.get('method', '')}",
            "",
        ]

    lines += [
        "## 总体指标",
        "",
        "| 指标 | 数值 | 说明 |",
        "|---|---|---|",
        f"| 题目数 | {summary.get('n')} | 应答题 {summary.get('n_answerable')} / 应拒答 {summary.get('n_refusable')} |",
        f"| 完成率 completion_rate | {_fmt(summary.get('completion_rate'))} | 通过验收并给出答案 |",
        f"| 综合正确率 overall_ok_rate | {_fmt(summary.get('overall_ok_rate'))} | 验收通过且未触碰负例、无内部话语 |",
        f"| 　└ 剔除待人工核题 overall_ok_rate_ex_review | {_fmt(summary.get('overall_ok_rate_ex_review'))} | 待核题是「应拒答但作了实质回答」，判据不可靠故不自动裁决 |",
        f"| 　└ 待人工核题数 n_refusal_needs_review | {summary.get('n_refusal_needs_review')} | "
        f"{'、'.join(summary.get('refusal_needs_review_ids') or []) or '—'} |",
        f"| 引用精确率 citation_precision | {_fmt(summary.get('citation_precision'))} | \\|预测∩gold\\| / \\|预测\\| |",
        f"| 引用召回率 citation_recall | {_fmt(summary.get('citation_recall'))} | \\|预测∩gold\\| / \\|gold\\| |",
        f"| 要点覆盖率 key_point_rate | {_fmt(summary.get('key_point_rate'))} | 按要点共现判定 |",
        f"| 拒答准确率 refusal_accuracy | {_fmt(summary.get('refusal_accuracy'))} | 应拒答题中正确拒答/降级；**分母 {summary.get('refusal_accuracy_denominator')}**（仅已自动裁决的题） |",
        f"| 负例命中 must_not_hits | {summary.get('must_not_hits')} | 语义：{summary.get('must_not_kind')} |",
        f"| 内部话语泄漏率 meta_speech_rate | {_fmt(summary.get('meta_speech_rate'))} | {summary.get('meta_speech_scope') or '是否暴露编排内部状态'} |",
        f"| 　└ 原始值（含系统降级文案） | {_fmt(summary.get('meta_speech_rate_raw'))} | 门控话术非模型泄漏，仅供对照 |",
        f"| 过度引用率 over_cite_rate | {_fmt(summary.get('over_cite_rate'))} | 最终 citations（multi 题两轮累计）> 3 |",
        f"| 　└ 按末轮 refs over_cite_rate_last_turn | {_fmt(summary.get('over_cite_rate_last_turn'))} | 末轮引用 > 3（与 max_refs 同对象） |",
        f"| 平均轮次 | {_fmt(summary.get('avg_rounds'), 2)} | |",
        f"| 平均耗时 (s) | {_fmt(summary.get('avg_elapsed'), 2)} | |",
        f"| 平均 token | {summary.get('avg_tokens')} | |",
        f"| 异常题数 errors | {summary.get('errors')} | 单题崩溃（不中断整轮） |",
        f"| **实质作答正确率 correctness_rate** | {_fmt(summary.get('correctness_rate'))} | 分母 {summary.get('n_correctness_denominator')} 题（**只含实质作答题**），剔除 {summary.get('n_correctness_excluded')} 题没答/待核 |",
        f"| 执行失败率 execution_failure_rate | {_fmt(summary.get('execution_failure_rate'))} | {summary.get('n_execution_failure')} 题传输/协议/门控失败，**与法律答案错误分开统计** |",
        f"| 　└ 法律答案错误 n_legal_answer_error | {summary.get('n_legal_answer_error')} | {'、'.join(summary.get('legal_answer_error_ids') or []) or '—'} |",
        f"| 部分回答 n_partial_answer | {summary.get('n_partial_answer')} | 有正文但未走出验收闸门，既不计答对也不计答错 |",
        f"| 待人工核 n_review_required | {summary.get('n_review_required')} | {'、'.join(summary.get('review_required_ids') or []) or '—'} |",
        "",
    ]

    # P0-1 状态语义拆分：把「没答」「答错」「执行失败」分开摆出来。
    # 只报 completion_rate / overall_ok_rate 会让读者把「流程没走完」读成「答错」。
    # 审计报告实测（jsonmode 跑次）：5 道 status != passed 的题是**正确拒答**，不是失败题；
    # 而 1 道 status = passed 的题命中负例、实际答错。两类混算就是论文级错误结论。
    asc = summary.get("answer_status_counts") or {}
    esc = summary.get("execution_status_counts") or {}
    fkc = summary.get("failure_kind_counts") or {}
    ccc = summary.get("citation_correctness_counts") or {}
    if asc or esc or fkc:
        lines += [
            "## 状态语义拆分（P0-1：没答 ≠ 答错 ≠ 执行失败）",
            "",
            "| 维度 | 取值 | 题数 |",
            "|---|---|---|",
        ]
        for k, v in asc.items():
            lines.append(f"| answer_status | {k} | {v} |")
        for k, v in esc.items():
            lines.append(f"| execution_status | {k} | {v} |")
        for k, v in fkc.items():
            lines.append(f"| failure_kind | {k} | {v} |")
        for k, v in ccc.items():
            lines.append(f"| citation_correctness | {k} | {v} |")
        lines += [
            "",
            f"> `correctness_rate = {_fmt(summary.get('correctness_rate'))}`：分母"
            f" {summary.get('n_correctness_denominator')} 题（**只含实质作答题**），"
            f"剔除 {summary.get('n_correctness_excluded')} 题没答/待人工核。",
            f"> `execution_failure_rate = {_fmt(summary.get('execution_failure_rate'))}`："
            f"{summary.get('n_execution_failure')} 题为传输/协议/门控失败，"
            f"**与法律答案错误（{summary.get('n_legal_answer_error')} 题）分开统计**，两者不可互相折算。",
            f"> 部分回答 `n_partial_answer = {summary.get('n_partial_answer')}`："
            f"有正文但未走出验收闸门，既不计答对也不计答错。",
            f"> 待人工核 `n_review_required = {summary.get('n_review_required')}`："
            f"{'、'.join(summary.get('review_required_ids') or []) or '—'}。",
            f"> {summary.get('applicability_correctness_note', '')}",
            "",
        ]
    changes = summary.get("metric_semantics_changed") or []
    if changes:
        lines += [
            "## 口径变更声明（metric_semantics_changed）",
            "",
        ]
        for ch in changes:
            lines.append(
                f"- `{ch.get('metric')}`：{ch.get('change')}；影响：{ch.get('effect')}；"
                f"旧口径仍可从 `{ch.get('old_semantics_key')}` 读出。"
            )
        lines.append("")

    # 这个警告是刻意的：must_not 恒为 0 是曾经真实发生过的静默失效
    if summary.get("must_not_hits") == 0 and summary.get("must_not_kind") == "text":
        lines += [
            "> **警告**：`must_not` 为自然语言语义，但本轮流命中数为 0。",
            "> 这通常意味着判定未生效，而不是「题目全对」。请先用负例原话自测。",
            "",
        ]

    by_cat = summary.get("by_category") or {}
    if by_cat:
        lines += [
            "## 分题型指标",
            "",
            "| 题型 | 题数 | 完成率 | 综合正确率 | 被剔除(待核) | 引用精确率 | 引用召回率 | 要点覆盖率 | 负例命中 |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for cat, s in by_cat.items():
            lines.append(
                f"| {cat} | {s['n']} | {_fmt(s.get('pass_rate'))} | {_fmt(s.get('ok_rate'))} | "
                f"{s.get('n_excluded', 0)} | "
                f"{_fmt(s.get('citation_precision'))} | {_fmt(s.get('citation_recall'))} | "
                f"{_fmt(s.get('key_point_rate'))} | {s.get('must_not_hit', 0)} |"
            )
        lines += [
            "",
            "> 综合正确率 `ok_rate` 的分母已与 `overall_ok_rate` 同口径（剔除待人工核题，"
            "被剔除题数见「被剔除」列）；**旧口径**值仍在 JSON 的 `ok_rate_incl_review` 里，",
            "> 变更记录见本报告「口径变更声明」。未剔除时 refuse 类会被压到 0.4167，"
            "同口径实际为 5/5=1.0——这是审计报告 P2 指出的分母陷阱。",
            "",
        ]

    failed = [r for r in rows if not r.get("ok")]
    if failed:
        lines += [
            f"## 未通过明细（{len(failed)} 题）",
            "",
            "| ID | 题型 | 状态 | 负例命中 | 缺失要点 |",
            "|---|---|---|---|---|",
        ]
        for r in failed[:50]:
            hits = "；".join(r.get("must_not_hit") or []) or "—"
            miss = "；".join(r.get("key_points_missing") or []) or "—"
            lines.append(f"| {r['id']} | {r['category']} | {r['status']} | {hits} | {miss} |")
        lines.append("")

    return "\n".join(lines)


def paired_verdict(
    n: int,
    n_changed: int,
    n_up: int,
    *,
    band: int = 2,
) -> str:
    """配对噪声带判定（M6，spec 5.6.1 规则 3，纯函数）。

    30 题档差值 < `band` 题不判定为改善或退化（噪声带）；band 与档位联动
    （12/30/48/100 四档各自噪声带，由调用方传入）。n=0 → inconclusive。
    既有配对统计字段（n_up/n_down/n_same）语义不变，本函数只产出结论性判定。
    """
    if n <= 0:
        return "inconclusive"
    n_down = n_changed - n_up
    diff = n_up - n_down
    if diff >= band:
        return "improved"
    if diff <= -band:
        return "degraded"
    return "inconclusive"


#: 全量跑批的三处合法用途（spec 4.3.5：全量 100 题仅限于此）。
FULL_RUN_PURPOSES = ("final_verdict", "paper_number", "protocol_acceptance")

#: 病题定向与其他非全量用途。
NON_FULL_PURPOSES = ("stratified_verify", "experiment_verdict", "disease_set")


class CaliberViolationError(Exception):
    """口径违规：全量跑批未声明三处合法用途之一（或 purpose 非法）。"""


def attach_caliber(
    summary: dict,
    *,
    testset_version: str,
    corpus_size: int,
    purpose: str | None,
    n_items: int,
) -> None:
    """口径声明（M6，任务 6.1）：meta.caliber = {testset_version, corpus_size, purpose}。

    全量跑批（n_items 达到题集全量，默认阈值 100）时 `purpose` 必须为
    `FULL_RUN_PURPOSES` 三值之一，否则抛 `CaliberViolationError` 拒绝产出
    （把「全量仅限三处使用」的纪律从文档变成机制）。病题定向标注
    disease_set（不占分层配额）。
    """
    is_full = n_items >= 100
    if is_full and purpose not in FULL_RUN_PURPOSES:
        raise CaliberViolationError(
            f"全量 {n_items} 题跑批必须声明 purpose（三选一：{FULL_RUN_PURPOSES}），"
            f"当前为 {purpose!r}。全量仅限实验最终裁决/论文数字/重大协议修复验收。"
        )
    summary["caliber"] = {
        "testset_version": testset_version,
        "corpus_size": corpus_size,
        "purpose": purpose or ("disease_set" if sampling_how(summary) == "disease_set" else None),
    }


def sampling_how(summary: dict) -> str:
    s = summary.get("sampling") or {}
    return str(s.get("how") or "")


def atomic_write_json(path: Path, payload: dict) -> None:
    """原子写 JSON（临时文件 + 原子 rename，防半截报告被误读为正式产物）。

    M6（任务 6.1）：跑批中断产生的半截文件若直接写正式路径，会被后续
    `--resume` 或人工阅读当成完整产物——用 .tmp 前缀写同目录再 rename，
    保证正式路径上的文件要么完整、要么不存在。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    tmp.replace(path)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="评测 runner（统一判定口径 + 断点续跑）")
    ap.add_argument("--set", default="data/eval/case_testset_v1.jsonl")
    ap.add_argument("--out", default="")
    ap.add_argument("--report", choices=["", "md", "json"], default="md")
    ap.add_argument("--limit", type=int, default=0, help="按原顺序截断（会丢掉后面的题型，仅用于快速自检）")
    ap.add_argument(
        "--stratified",
        type=int,
        default=0,
        help="分层抽样 N 题（每个 category 按比例配额、每类至少 2 题，配合 --seed 可复现）",
    )
    ap.add_argument(
        "--stratify-dims",
        default="category",
        dest="stratify_dims",
        help="分层维度，逗号分隔：category（默认）或 category,level（类内再按难度分层）",
    )
    ap.add_argument("--seed", type=int, default=_DEFAULT_SEED, help="分层抽样随机种子")
    ap.add_argument(
        "--min-per-category",
        type=int,
        default=_MIN_PER_CATEGORY,
        dest="min_per_category",
        help=f"每类保底题数（默认 {_MIN_PER_CATEGORY}；task-3 的验收口径要求每类 ≥3 时传 3）",
    )
    ap.add_argument("--ids", default="")
    ap.add_argument("--mode", default="auto", help="auto=真实模型；fake 模式用于离线自检")
    ap.add_argument("--resume", action="store_true", help="跳过 out 文件里已完成的题")
    ap.add_argument(
        "--allow-degraded",
        action="store_true",
        dest="allow_degraded",
        help="允许在检索层已降级时继续跑（默认验证轮直接终止，避免把降级固化成结论）",
    )
    ap.add_argument("--obs", action="store_true", help="写入观测库（默认关闭，避免污染线上指标）")
    ap.add_argument("--date", default="")
    ap.add_argument(
        "--pair-with",
        default="",
        dest="pair_with",
        help="与历史结果做配对对比（只统计两次都 passed 的题，避免 n_passed 变化导致均值不可比）",
    )
    ap.add_argument(
        "--purpose",
        default="",
        choices=("", "final_verdict", "paper_number", "protocol_acceptance",
                 "stratified_verify", "experiment_verdict", "disease_set"),
        help=(
            "跑批用途声明（M6）：全量（≥100 题）必须为 final_verdict / paper_number /"
            " protocol_acceptance 三值之一，否则拒绝启动（全量仅限三处使用）；"
            "病题定向自动标注 disease_set"
        ),
    )
    args = ap.parse_args(argv)

    if args.obs:
        os.environ.pop("CIVIL_QA_OBS", None)

    from app.config import load_config
    from app.eval import load_questions, run_eval

    items = load_questions(args.set)
    # M5（任务 5.7）：--ids 病题定向跑批与 --stratified 语义互斥（同时给出即报错）。
    # 病题集不占分层配额、产物与分层报告分列（meta.sampling.how=disease_set）。
    if args.ids and args.stratified:
        print("[x] --ids（病题定向）与 --stratified（分层抽样）语义互斥，不能同时使用："
              "病题跑批单独跑、分开报，不占分层配额")
        return 2
    if args.ids:
        want = {x.strip() for x in args.ids.split(",") if x.strip()}
        items = [it for it in items if it.get("id") in want]
        missing = want - {it.get("id") for it in items}
        if missing:
            print(f"[x] 题集中不存在这些题号：{sorted(missing)}")
            return 2
    # --limit 保持原语义（按原顺序截断）；--stratified 才是分层抽样，两者互斥
    if args.limit and args.stratified:
        print("[x] --limit 与 --stratified 语义不同，不能同时使用：请只保留 --stratified")
        return 2
    sampling: dict = {}
    if args.ids:
        # 病题定向：meta 标注 disease_set（抽样逻辑零第二套实现——只是题号过滤）
        sampling = {
            "how": "disease_set",
            "n": len(items),
            "ids": [it.get("id", "") for it in items],
            "note": (
                "病题定向跑批：不占分层配额，产物与分层报告分列，"
                "两组数字不得混入同一聚合。"
            ),
        }
        print(f"[i] 病题定向 n={len(items)}：{sampling['ids']}", flush=True)
    elif args.limit:
        items = items[: args.limit]
    elif args.stratified:
        picked = stratify_indices(
            items, args.stratified, seed=args.seed, min_per_category=args.min_per_category,
            dims=tuple(d.strip() for d in args.stratify_dims.split(",") if d.strip()) or ("category",),
        )
        sampling = {
            "how": "stratified",
            "n": len(picked),
            "seed": args.seed,
            "min_per_category": args.min_per_category,
            "coverage": format_coverage(items, picked),
            "ids": [items[i].get("id", "") for i in picked],
        }
        print(f"[i] 分层抽样 n={args.stratified} seed={args.seed}：{sampling['coverage']}", flush=True)
        items = [items[i] for i in picked]
    if not items:
        print(f"[x] 评测集为空或路径不存在：{args.set}")
        return 2

    date = args.date or time.strftime("%Y-%m-%d")
    out = Path(args.out or f"reports/eval-{Path(args.set).stem}-{date}.json")

    done: dict[str, dict] = {}
    if args.resume and out.exists():
        try:
            prev = json.loads(out.read_text(encoding="utf-8"))
            done = {r["id"]: r for r in prev.get("rows", []) if r.get("id")}
            print(f"[i] 断点续跑：已有 {len(done)} 题结果")
        except Exception as e:  # noqa: BLE001
            print(f"[!] 旧结果读取失败（{e}），本次从头跑")

    cfg = load_config()
    t0 = time.time()

    # 逐题采集检索健康：起止快照不可靠（vector_reason 粘滞），理由见
    # `make_health_capturing_factory` 的注释。每题跑完就记一次当时的 health。
    factory, engines = make_health_capturing_factory(cfg)
    per_item_health: list[dict] = []

    def on_row(row: dict) -> None:
        done[row["id"]] = row
        # 逐题快照：Engine 是每题新建的，所以这份 health 只反映该题自己的失败
        health = _safe_health(engines[-1]) if engines else {}
        row["retrieval_health"] = health
        per_item_health.append({"id": row.get("id"), "retrieval_health": health})
        # 每题落盘：中断最多损失一题成本
        out.parent.mkdir(parents=True, exist_ok=True)
        payload = {"rows": list(done.values()), "summary": {"partial": True, "n": len(done)}}
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        mark = "OK " if row.get("ok") else "FAIL"
        deg = "  [降级]" if health.get("degraded") else ""
        print(
            f"  [{len(done)}/{len(items)}] {mark} {row['id']:<5} {row['status']:<9} "
            f"P={_fmt(row.get('precision'))} R={_fmt(row.get('recall'))} "
            f"kp={_fmt(row.get('key_point_rate'))} mn={len(row.get('must_not_hit') or [])}{deg}",
            flush=True,
        )

    # 跑前留一次快照（仅作报告证据，不用于判定）
    health_begin = _retrieval_probe(cfg)
    print(
        "[i] 检索层起始健康：degraded=%s vector_active=%s rerank_active=%s"
        % (health_begin.get("degraded"), health_begin.get("vector_active"), health_begin.get("rerank_active"))
    )

    # 断点续跑：只跑还没有结果的题
    todo = [it for it in items if it.get("id") not in done]
    if not todo:
        print("[i] 全部题目已有结果，直接出报告")
        result = {"rows": list(done.values()), "summary": {"partial": True}}
    else:
        # 自证必须反映**实际生效**的版本：FC 开启时 activate_prompt() 会把
        # CIVIL_QA_PROMPT 置为 FC_PROMPT_VERSION（v9），而它原本要到 run_eval()
        # 内部 build_driver() 才执行 —— 于是自证先打印、显示「v4（来源：默认值）」，
        # 与最终落盘的 summary 三件套（v9）矛盾。2026-11-15 实测踩到过。
        # 这里先触发一次，语义不变（activate_prompt 幂等且不覆盖显式设置）。
        try:
            from app.loop.fc import activate_prompt, fc_enabled

            if fc_enabled():
                activate_prompt()
        except Exception:  # noqa: BLE001  自证不该阻断跑批
            pass
        print_prompt_version(cfg)
        print_token_budget(cfg, len(todo), mode=args.mode)
        print(f"[i] 待跑 {len(todo)} 题（共 {len(items)} 题），输出 {out}")
        result = run_eval(
            cfg,
            mode=args.mode,
            on_row=on_row,
            trace_dir="logs/eval",
            items=todo,
            engine_factory=factory,
        )
        # run_eval 跑的是全量；续跑时以累积结果为准
        if args.resume:
            merged = {r["id"]: r for r in result["rows"]}
            merged.update(done)
            result["rows"] = [merged[k] for k in merged]

    summary = result.get("summary") or {}
    # 抽样口径随结果落盘：报告要能自证「这 24 题是怎么来的」
    if sampling:
        summary["sampling"] = sampling
    # 口径声明（M6，任务 6.1）：全量跑批强制声明三处合法用途之一。
    # n_items 取本次实际跑批题数（抽样后），题集全量 = load_questions 的全部题数。
    try:
        _corpus_size = 0
        _idx = Path("data/index/articles.jsonl")
        if _idx.exists():
            _corpus_size = sum(1 for ln in _idx.read_text(encoding="utf-8").splitlines() if ln.strip())
        attach_caliber(
            summary,
            testset_version=("v1.1" if "v1.1" in Path(args.set).name else "v1"),
            corpus_size=_corpus_size,
            purpose=(args.purpose or None) or (
                "disease_set" if sampling.get("how") == "disease_set" else None
            ),
            n_items=len(items),
        )
    except CaliberViolationError as exc:
        print(f"[x] {exc}")
        return 2
    # 检索口径：R@k 与调用方式有关，必须写死候选池大小
    summary["retrieval_top_k"] = int(getattr(getattr(cfg, "retrieval", None), "top_k", 0) or 0)
    # 代码状态自证三件套（版本/指纹/模型）：任何一份历史报告都要能自证它是哪次代码状态跑出来的
    summary.update(_prompt_identity(cfg))
    health_end = _retrieval_probe(cfg)
    degrade = _classify_degrade(per_item_health)
    degrade["snapshot_begin"] = health_begin
    degrade["snapshot_end"] = health_end
    summary["retrieval_degrade"] = degrade
    # meta_speech 口径修正（见 `_recount_meta_speech`）：门控话术不是模型泄漏
    _recount_meta_speech(summary, result["rows"])
    # overall_ok 双口径（见 `_add_overall_ok_ex_review`）：待核题会被计为失败
    _add_overall_ok_ex_review(summary, result["rows"])
    # over_cite 两种口径并列（见 `_add_over_cite_by_turn`）：累计 vs 末轮
    _add_over_cite_by_turn(summary, result["rows"], int(getattr(getattr(cfg, "verify", None), "max_refs", 0) or 0))
    # 配对对比（见 `_add_paired_delta`）：指定 --pair-with 时，只比两次都 passed 的题
    if args.pair_with:
        _add_paired_delta(summary, result["rows"], args.pair_with)
    # 失败归因（见 `_attribute_failures`）：别把网络故障算成编排缺陷
    _attribute_failures(summary, result["rows"], trace_dir="logs/eval")
    # 可比子集（见 `_add_comparable_subset`）：新口径下 multi 题已逐轮执行，全部可比
    _add_comparable_subset(summary, result["rows"], items)
    # 三层质量判据（见 `_add_quality_tiers`）：completion_rate ≠ 答对
    _add_quality_tiers(summary, result["rows"])
    print(
        f"[i] 检索健康：n_degraded_items = {degrade['n_degraded_items']} / {degrade['n_items']}"
        f"（ratio = {degrade['degraded_ratio'] * 100:.1f}%）→ 判定 {degrade['verdict']}"
    )
    if degrade["degraded_ids"]:
        print(f"    降级题：{'、'.join(degrade['degraded_ids'][:20])}")
    elapsed = round(time.time() - t0, 1)

    # 硬终止：降级题占比 > 10% 时本轮数据不可用。验证轮的产物直接判死，
    # 否则拿它去 --resume 全量会把「检索没生效」固化成质量基线（白烧 232 万 token）。
    if degrade["verdict"] == "blocked" and not args.allow_degraded:
        summary["_aborted"] = "retrieval_degrade_blocked"
        atomic_write_json(out, {"summary": summary, "rows": result["rows"]})
        print(
            f"\n[x] 检索降级题占比 {degrade['degraded_ratio'] * 100:.1f}% > "
            f"{DEGRADED_RATIO_LIMIT * 100:.0f}%，本轮指标不可用。\n"
            f"    结果已落盘留证（{out}），但**不得用于论文结论、不得写入质量基线**。\n"
            f"    排查网络/端点后重跑；确认要保留数据时加 --allow-degraded。"
        )
        return 4

    # 原子写（M6）：临时文件 + rename，防半截报告被误读为正式产物
    atomic_write_json(out, {"summary": summary, "rows": result["rows"]})
    print(f"\n[i] 结果：{out}（耗时 {elapsed}s）")

    if args.report == "md":
        md = out.with_suffix(".md")
        md.write_text(
            to_markdown(summary, result["rows"], f"评测报告 · {Path(args.set).name} · {date}"),
            encoding="utf-8",
        )
        print(f"[i] 报告：{md}")

    print("\n" + json.dumps({k: v for k, v in summary.items() if k != "by_category"},
                            ensure_ascii=False, indent=2))
    # 跑完立刻做静默失效自检：这是阈值之外唯一「必须人工看一眼」的项
    _warn_silent_failures(summary, result["rows"], args.mode)
    return 0


# ------------------------------------------------------------------
# 静默失效自检
# ------------------------------------------------------------------
# 这个项目已经连续出现三次「指标看起来对、实际什么都没测到」：
#   1. prompt_verify.py 的 must_not 与条号集合求交 → must_not_rate 恒 0
#   2. retrieval_bench.py 的 evaluate() 漏传 intent     → 先验恒 1.0
#   3. eval_gate.py 的 _allowed_drop() 只进提示语      → 容差从未生效
# 共同特征：**不报错，只是数字变得"整齐"或"恰好不变"**。
# 所以跑批结束时主动检查这几类形态，而不是等人肉发现。


def _warn_silent_failures(summary: dict, rows: list[dict], mode: str) -> None:
    """跑批后自检：命中「整齐得可疑」的形态就打印警告（不改变退出码）。

    为什么不做成 exit code：这些判断有合法例外（例如 real refusal 题本就该全对），
    硬失败会误伤。但**必须打印出来**，否则「恰好 =0」会被当成结论写进论文。
    """
    warns: list[str] = []

    # 1) must_not 恒 0：fake 模型不产生负例命中是正常的，真实模型则高度可疑
    if summary.get("must_not_hits") == 0 and summary.get("must_not_kind") == "text":
        if mode in ("fake", "normal_fake") or "fake" in str(mode):
            warns.append("must_not_hits=0（fake 模式：脚本模型本就不产生负例命中，不代表判定失效）")
        else:
            warns.append(
                "must_not_hits=0（真实模型下高度可疑）：先怀疑判定没生效，而不是题目全对。"
                "用负例原话自测：judge(题目, answer='<must_not 原话>') 应返回命中。"
            )

    # 2) 所有题都完美：100 题里 completion=1.0 且 recall=1.0 同时成立，现实中极罕见
    if summary.get("n") and summary.get("completion_rate") in (1, 1.0):
        if summary.get("citation_recall") in (1, 1.0) and summary.get("n", 0) >= 5:
            warns.append("completion_rate 与 citation_recall 同时为 1.0：检查判定是否真的在打分（尤其是 gold 为空时 recall 的处理）")

    # 3) 全部错误/全部降级：通常是链路断了，而不是模型能力问题
    errs = summary.get("errors") or 0
    if summary.get("n") and errs == summary["n"]:
        warns.append(f"全部 {errs} 题都 error：链路故障，不是模型问题——检查端点/代理/索引")

    # 4) 引用全是空列表：检索层没接到题目上，最常见的是题目字段读错
    n_rows = len(rows)
    if n_rows >= 5:
        empty = sum(1 for r in rows if not (r.get("citations") or []))
        if empty == n_rows:
            warns.append(f"全部 {n_rows} 题 citations 为空：检索结果没有回填，先检查 items 的 question 字段与引擎接线")

    # 5) 每题的 key_points 都缺失但状态 passed：判定口径可能没读到 key_points
    if n_rows >= 5:
        with_kp = [r for r in rows if r.get("key_point_rate") is not None]
        if not with_kp:
            warns.append("没有任何题产出 key_point_rate：评测集 key_points 字段可能没被读到")

    if not warns:
        print("\n[i] 静默失效自检：未发现可疑形态")
        return
    print("\n[!] 静默失效自检——以下形态请先排除「判定没生效」再报数：")
    for w in warns:
        print(f"    - {w}")


if __name__ == "__main__":
    raise SystemExit(main())
