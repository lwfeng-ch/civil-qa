"""Safe retrieval evidence for private evaluation events and batch comparisons."""

HEALTH_STATES = ("healthy", "disabled", "degraded", "unknown", "no_search")
_FAULTS = {"missing_api_key", "index_missing", "init_failed", "search_failed", "failed", "cooldown", "low_spread"}


def _layer_status(snapshot, layer):
    active = snapshot.get(f"{layer}_active")
    reason = snapshot.get(f"{layer}_reason")
    if reason is None:
        return "healthy" if active is True and f"{layer}_reason" in snapshot else "unknown"
    if not isinstance(reason, str):
        return "unknown"
    if reason == "disabled":
        return "disabled" if active is False else "unknown"
    if layer == "rerank" and reason == "too_few_candidates" and isinstance(active, bool):
        return "too_few_candidates"
    # The suffix can contain an external error. Never persist it or *_last_error.
    code = reason.partition(":")[0]
    return code if code in _FAULTS else "unknown"


def search_health(snapshot):
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    vector = _layer_status(snapshot, "vector")
    rerank = _layer_status(snapshot, "rerank")
    layers = {vector, rerank}
    if snapshot.get("degraded") is True or layers & _FAULTS:
        status = "degraded"
    elif snapshot.get("degraded") is not False or "unknown" in layers:
        status = "unknown"
    elif "disabled" in layers:
        status = "disabled"
    else:
        status = "healthy"
    return dict(retrieval_status=status, vector_status=vector, rerank_status=rerank)


def combine_health(statuses):
    """Keep evidence of a failure even if later searches or turns recover."""
    seen = set(statuses)
    for status in ("degraded", "unknown", "disabled", "healthy"):
        if status in seen:
            return status
    return "no_search"


def summarize_health(rows):
    counts = dict.fromkeys(HEALTH_STATES, 0)
    for row in rows:
        status = row.get("retrieval_health")
        counts[status if status in HEALTH_STATES else "unknown"] += 1
    return counts


def _limitation(run, summary):
    if run["status"] != "completed" or run["done"] != run["total"]:
        return "未完成"
    if not run["model"] or not run["profile_hash"]:
        return "运行条件缺失"
    counts = summary.get("retrieval_health_counts")
    if (
        not isinstance(counts, dict)
        or counts.keys() != set(HEALTH_STATES)
        or any(type(n) is not int or n < 0 for n in counts.values())
        or sum(counts.values()) != run["total"]
    ):
        return "检索证据不足"
    if counts["degraded"]:
        return "曾发生检索降级"
    if counts["unknown"] or counts["no_search"]:
        return "含未知或未检索题"
    if counts["disabled"] and counts["healthy"]:
        return "检索开关状态不一致"
    if counts["disabled"] and summary.get("disabled_layers") not in (["vector"], ["rerank"], ["vector", "rerank"]):
        return "关闭的检索层不明或不一致"
    if summary.get("attribution_version") != "v2":
        return "归因口径缺失或不一致"
    denominator = summary.get("n_ok_rate_denominator")
    if type(denominator) is not int or not 0 < denominator <= run["total"] or summary.get("overall_ok_rate") is None:
        return "无有效合格率样本"
    return ""


def compare_health(current, summary, other, other_summary):
    for label, run, data in (("当前批次", current, summary), ("对照批次", other, other_summary)):
        reason = _limitation(run, data)
        if reason:
            return False, label + reason
    if current["model"] != other["model"]:
        return False, "模型不同"
    if current["profile_hash"] != other["profile_hash"]:
        return False, "运行配置不同"
    disabled = summary["retrieval_health_counts"]["disabled"]
    if disabled != other_summary["retrieval_health_counts"]["disabled"] or (
        disabled and summary["disabled_layers"] != other_summary["disabled_layers"]
    ):
        return False, "检索开关状态不同"
    return True, "同条件，含主动关闭项" if disabled else "同条件"
