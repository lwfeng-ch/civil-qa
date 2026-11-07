"""公开端点：健康检查与条文详情（问答页引用核验需要匿名可读）。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response

from ..corpus.db import connect as db_connect
from ..net import proxy_env_problems
from .runtime import cfg, retriever

router = APIRouter(prefix="/api", tags=["public"])


@router.get("/health")
def health(request: Request) -> dict:
    """存活探针（liveness）：进程能响应即为 ok。

    刻意不在这里判断依赖——依赖挂掉时让编排系统重启进程没有意义，
    只会把一次降级放大成一轮滚动重启。依赖可用性由 /api/ready 回答。

    但**检索层是否真的在走向量**要在这里露出（`vector_active`）：
    liveness 不拦它，却必须能看见它。历史上向量层静默失效时，问答照常返回、
    指标悄悄掉 0.1，程序一声不吭——把「有没有在走」暴露成一个布尔值是最廉价的解法。
    """
    c = cfg()
    vector_active = None
    try:
        vector_active = bool(retriever().health.get("vector_active"))
    except Exception:  # noqa: BLE001 健康快照拿不到不影响 liveness
        vector_active = None
    return {
        "ok": True,
        "version": request.app.version,
        "index_exists": c.index_path.exists(),
        "provider": c.llm.provider,
        "model": c.llm.model,
        "articles": len(retriever().articles) if c.index_path.exists() else 0,
        "auth_enabled": bool(c.auth.enabled),
        # 只观测、不判死：None 表示快照本身拿不到
        "vector_active": vector_active,
    }


@router.get("/ready")
def ready(response: Response) -> dict:
    """就绪探针（readiness）：能否提供「有依据的答案」。

    只拦不可降级的依赖——索引文件存在、条文真正加载出来、语料库可读，
    缺一即 503，因为没有条文就没有可核验的引用。

    刻意不拦可降级的依赖：
      - 向量 / 精排不可用 → 退化为 BM25，仍能给出带引用的答案
      - 观测库写失败 → 旁路，问答行为不变
      - 身份库异常 → 匿名仍可问答
    把它们算进 readiness，会让负载均衡把还能正常回答的实例踢下线，
    属于「健康检查自己制造故障」。
    """
    c = cfg()
    index_exists = c.index_path.exists()
    articles = 0
    if index_exists:
        try:
            articles = len(retriever().articles)
        except Exception:  # noqa: BLE001 索引损坏按未加载处理，由 readiness 拒流
            articles = 0

    checks = {
        "index_exists": index_exists,
        "articles_loaded": articles > 0,
        "articles_complete": articles >= c.corpus.expected_total,
        "corpus_db": c.db_path.exists(),
    }
    try:
        retrieval = retriever().health
    except Exception:  # noqa: BLE001 健康快照拿不到不影响判定
        retrieval = {}

    # 代理变量畸形不是「依赖不可用」，而是「出网调用一定失败」的前置环境缺陷。
    # 它不进 checks（否则会把还能用 BM25 回答的实例判成不可服务），但必须可见：
    # 该缺陷曾把本机问题伪装成远端 500，导致整组检索实验数据作废。
    proxy_problems = proxy_env_problems()

    serverable = checks["index_exists"] and checks["articles_loaded"] and checks["corpus_db"]
    if not serverable:
        response.status_code = 503

    # 检索层的降级与 reasons 必须出现在 readiness 顶层，而不是只藏在嵌套快照里：
    # 负载均衡/跑批脚本读的是这个响应，如果降级只在深处可见，就会「看着 ok 而实际在
    # BM25-only 跑」，实测掉 0.1 召回都不报错——这类沉默失效已经骗过一次跑批。
    # 注意它与 `degraded`（索引不完整）是两件不同的降级，不能合并：一个是软数据缺陷，
    # 一个是可选检索层不可用。
    retrieval_degraded = bool(retrieval.get("degraded")) if retrieval else False
    retrieval_reasons = {
        k: retrieval.get(k)
        for k in ("vector_reason", "rerank_reason",
                  "vector_last_error", "rerank_last_error")
        if retrieval and retrieval.get(k) is not None
    }

    return {
        "ok": serverable,
        # 索引不完整仍可服务，但要在监控上看得见：这是软降级，不是硬故障
        "degraded": serverable and not checks["articles_complete"],
        "checks": checks,
        "articles": articles,
        "expected_total": c.corpus.expected_total,
        "retrieval": retrieval,
        # 检索层是否降级 + 具体原因（顶层，便于告警直接取用）
        "retrieval_degraded": retrieval_degraded,
        "retrieval_reasons": retrieval_reasons,
        "network": {"proxy_env_problems": proxy_problems},
    }


@router.get("/article")
def get_article(id: str) -> dict:
    c = cfg()
    conn = db_connect(c.db_path)
    try:
        row = conn.execute("SELECT * FROM articles WHERE id = ?", (id,)).fetchone()
        if not row:
            raise HTTPException(404, "条文不存在")
        return dict(row)
    finally:
        conn.close()
