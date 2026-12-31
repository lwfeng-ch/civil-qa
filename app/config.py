"""配置加载：YAML 为唯一事实源，环境变量可覆盖敏感项与运行模式。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field, fields, is_dataclass
from difflib import get_close_matches
from pathlib import Path
from typing import Any, get_type_hints

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config.yaml"


@dataclass
class CorpusConfig:
    raw_dir: str = "data/raw/minfadian"
    index_dir: str = "data/index"
    law_name: str = "中华人民共和国民法典"
    law_abbr: str = "民法典"
    effective_date: str = "2021-01-01"
    expected_total: int = 1260


@dataclass
class RetrievalConfig:
    top_k: int = 8
    rrf_k: int = 60
    bm25_k1: float = 1.5
    bm25_b: float = 0.75
    vector_enabled: bool = False
    vector_backend: str = "nvidia"   # nvidia | local（local 走 sentence-transformers）
    vector_model: str = "nvidia/nemotron-3.5-embed-8b"
    article_boost: float = 3.0
    domain_prior: bool = True
    rerank_enabled: bool = False
    rerank_backend: str = "nvidia"   # nvidia | local
    rerank_model: str = "nvidia/nemotron-3.5-rerank-8b"

    # ---- 精排候选池（两段实测并列，别只读一段就改） ----
    # 只把最多的 rerank_candidates 条送远端精排：逐对打分既慢又贵。
    # 2026-11-06（语料 1260 条）：候选 20→30 时 30 题分层 R@10 由 0.6450 升到 0.6763，
    #   说明确有 gold 落在 RRF 第 21–30 名；当时再往上（40/60）未见增益。
    # 2026-11-24 复测（语料已扩到 3154 条，旧结论不再适用）：全量 100 题（n=88 带 gold）
    #   30→50 → R@5 +3.64pt、R@10 +4.20pt、full_cover@10 +2.27pt、MRR −0.92pt（噪声量级），
    #   端点耗时无明显恶化，rerank 429 未增加。见 reports/F2-候选池A-B-2026-11-24.md。
    # 故默认取 50；回退到旧行为：`CIVIL_QA_RERANK_CANDIDATES=30`。
    rerank_candidates: int = 50
    # 分数融合权重。**实测 logit 绝对值本身带信息**：30 题分层上扫
    # 0.0/0.35/0.6/1.0 → R@10 0.5865/0.6186/0.6859/0.6891、MRR 0.608/0.6542/0.726/0.8333。
    # 纯 RRF 明显最差，权重越大越好，故取 0.7（兼顾「logit 单调可加」与保留少量 RRF 名次信息；
    # 1.0 与 0.7 的 R@10 仅差 0.013，但 0.7 在单题（押金）上更稳）。
    rerank_weight: float = 0.7
    # 判别力自检下限：候选集 logit 的 max-min 小于该值即判为「本次精排无判别力」，
    # 直接跳过精排、按 RRF 原名次返回。负判别力的精排比没有精排更糟。
    # 注意：单题（押金）spread 只有 0.2 量级，但 30 题样本上多数题 spread > 0.95，
    # 所以这个阈值只该拦下真正退化的批次，不能按单题观测定得过高。
    rerank_min_spread: float = 0.5
    # score：融合 = w*归一logit + (1-w)*归一RRF；rank：名次级融合
    # 1/(rrf_k+rank_rerank) + 1/(rrf_k+rank_rrf)。logit 绝对值无意义时名次仍可用。
    rerank_fusion: str = "score"

    # ---- 召回深度 ----
    # 每一路召回的取数倍率：final_k * recall_depth。默认 5 与旧值 3 相比，
    # 30 题分层 R@10 由 0.6442 升到 0.6923（T46 这类 gold 在 BM25 #397 的题才召得回来）。
    # 深度再加大（8/12）无增益，只是多算 BM25 分。
    recall_depth: int = 5

    # ---- 元数据先验（只加分，不惩罚） ----
    # 章先验倍数。30 题分层实测（健康态、精排融合后）：1.0→R@10 0.7596 / MRR 0.7641，
    # 1.3→0.8429 / 0.8077，1.5→0.8590 / 0.8109，1.7→0.8590 / 0.8141，2.0→0.8590 / 0.8397。
    # 也就是说 1.7–2.0 在小样本上更好。**这里仍取 1.3，理由不是数据，而是风险控制**：
    # 30 题样本上「越大约好」极可能是过拟合（本项目已有先例：押金单题最优 1.6 时，
    # 全局 R@10 反而从 0.4103 掉到 0.3910）。定值前必须用全量 88 题交叉验证，
    # 验证脚本 reports/_tmp/full_sweep2.py 附带 n_degraded 健康门控；
    # 截至 2026-11-07 该全量验证因端点抖动全部 DISCARD，尚未取得可用数据。
    # 换值只改这一个数字即可，但请先把两组全量数字贴进 reports/component-ablation.md。
    chapter_prior_boost: float = 1.3
    # 编先验：只对命中的编加分。旧实现还对非命中编做惩罚 1.0-0.15*conf，
    # 实测纯负收益（跨编题的正确条文被自己压下去），已删除。
    # 注意编先验被 confidence 稀释（w = 1+(boost-1)*conf），实际效力只有 1.05–1.10，
    # 这是刻意的：编的粒度太粗，让它主导会把同编内的错章推上来。
    domain_prior_boost: float = 1.15
    prior_cap: float = 1.6


@dataclass
class LoopConfig:
    max_turns: int = 8
    wall_time_s: float = 300.0
    # 100 万上下文下，按 70% 设预算留余量：预算本身不是目标，是防止无界增长的闸门
    token_budget: int = 700000
    action_budget: int = 10
    doom_repeats: int = 2
    no_progress_rounds: int = 2
    max_plan_queries: int = 4
    observation_max_chars: int = 8000
    verify_max_retries: int = 2
    history_pairs: int = 12          # 回填的历史轮数（问+答算一对）
    history_max_chars: int = 8000    # 单条历史消息的截断长度


@dataclass
class LLMConfig:
    provider: str = "fake"  # fake | openai
    base_url: str = "https://integrate.api.nvidia.com/v1"
    model: str = "nvidia/nemotron-3.5-bolt-e4b"
    api_key: str = ""
    # 请求协议风格，决定 `build_driver` 用哪个适配器（不是供应商名）：
    #   openai = OpenAI 兼容 /chat/completions（NVIDIA、DeepSeek、通义、vLLM、OpenRouter…）
    #   gemini = Google Interactions API（/interactions + Api-Revision 头）
    # 默认 openai，且 `provider` 仍是 openai/fake —— 所以不选 gemini 时装配行为逐位不变。
    api_style: str = "openai"
    temperature: float = 0.0
    top_p: float = 0.95
    # 上下文窗口按 100 万 token 配置（需求指定；接口 /models 未返回 context_length，
    # 实际可用上限以服务端为准）。输出预算与上下文窗口是两件事：max_tokens 只控输出。
    context_window: int = 1_000_000
    max_tokens: int = 16384
    max_tokens_cap: int = 65536
    timeout_s: float = 120.0
    reasoning: bool = False
    # 关闭服务端「思考」模式（`chat_template_kwargs={"enable_thinking": false}`）。
    #
    # 为什么需要（2026-12-14 实测）：nemotron-3.x 系列是推理型模型，返回体里除
    # `content` 外还有一大段 `reasoning_content`，而这段推理**同样消耗 wall clock**。
    # 本项目的循环每轮只要一个几十字符的 JSON decision，推理却动辄 200–1700 字符，
    # 于是 3 轮问答被拖到 295s，直接贴着 `loop.wall_time_s=300` 的门控线，
    # 再慢一点就触发 gate=wall_time 降级（实测 370.9s 已发生过一次）。
    # 同一请求加该字段后：content 完全一致，reasoning 归零，耗时 2.5s→1.2s。
    #
    # 默认 False（不发该字段）：请求体与改动前逐位一致，非推理端点不受影响。
    # 只对接受 chat_template_kwargs 的 OpenAI 兼容端点有意义，其他端点应保持关闭。
    disable_thinking: bool = False
    referer: str = ""
    app_name: str = ""
    max_retries: int = 3


#: Google 端点的 base_url 与默认对话模型。
#:
#: 写成模块常量而不是散落字面量，并配一条「与 `app.loop.providers` 不漂移」的守卫测试
#: （`tests/test_api_style_env.py`）。只在 `CIVIL_QA_API_STYLE=gemini` 且用户**未显式**
#: 指定 base_url / model 时才会被使用——显式值永远优先。
GEMINI_DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_DEFAULT_MODEL = "gemini-4-hydrogen"


@dataclass
class NvidiaConfig:
    """NVIDIA NIM 三件套的接入参数。

    embed 与 chat 走同一 OpenAI 兼容网关（integrate.api.nvidia.com/v1），
    rerank 走独立的 retrieval 端点（ai.api.nvidia.com），所以 base_url 与 url 分开配置。
    鉴权统一 Bearer。api_key 只从环境变量注入，不写进 config.yaml。
    """

    api_key: str = ""
    embed_base_url: str = "https://integrate.api.nvidia.com/v1"
    rerank_url: str = "https://ai.api.nvidia.com/v1/retrieval/nvidia/nemotron-3.5-rerank-8b/reranking"
    # 2026-10-23 实测（同账号、同端点、各 5 次）：
    #   nvidia/nemotron-3.5-embed-8b  query 0/5、passage 0/5  -> 恒返回 500 service inference failed
    #   nvidia/nemotron-3.5-embed-1b  query 1/5、passage 1/5  -> 间歇性 500
    #   nvidia/nemotron-3.5-embed-1b  query/passage 均可用，2048 维（旧 3-embed-1b 已于 2026-11-23 下线）
    # 换模型必须重建向量索引（不同模型的向量空间不兼容），因此这里不做跨模型自动降级——
    # 混用两个模型的向量会得到「能算、但无意义」的相似度，比直接降级更危险。
    embed_model: str = "nvidia/nemotron-3.5-embed-1b"
    rerank_model: str = "nvidia/nemotron-3.5-rerank-8b"
    embed_batch: int = 32
    # 实测单批 32 条约 29 秒；1260 条串行需 20 分钟，故按批并发。
    # 并发度过高会触发 429，客户端已按 Retry-After 退避。
    embed_concurrency: int = 4
    # 实测：纯文本输入必须 modality=["text"]，传 text_image 会 422；
    # 仅在输入里真的带图时才允许切换成 text_image。
    embed_modality: str = "text"
    embed_truncate: str = "END"
    embed_dimensions: int = 0  # 0 = 用模型默认（nemotron-3.5-embed-1b 实测 2048 维）
    input_type_doc: str = "passage"
    input_type_query: str = "query"
    timeout_s: float = 120.0
    max_retries: int = 3
    max_tokens: int = 1600


@dataclass
class VerifyConfig:
    # 最终展示条数上限（verdict.py 截断 citations 列表用）。必须与 max_refs 同值：
    # 8/6 不同源时第 7 条引用能过验收却在展示层被静默丢弃（P0-3，2026-11-22 对齐）。
    max_citations: int = 6
    # 引用数量门控：罗列整章条文不是论证。0 = 不限。
    #
    # **默认值必须与 config.yaml 一致**（那里是 6）。阈值取 6 而非 5 有实测依据：
    # 打回后模型稳定收敛在 6 条附近，设 5 会让它反复改不动而放弃（见 verdict.py 同处注释）。
    #
    # 历史教训：config.yaml 曾写 `max_ref`（少个 s），而加载器对未知键 `continue`，
    # 于是门控静默失效。现在两处严格一致，且 tests/test_config_validation.py 有校验。
    max_refs: int = 6
    number_anchor: bool = True
    article_anchor: bool = True
    repeal_guard: bool = True


@dataclass
class SecurityConfig:
    mask_pii: bool = True
    store_masked: bool = True


@dataclass
class SafetyConfig:
    enabled: bool = True
    max_question_chars: int = 2000
    max_answer_chars: int = 8000
    input_block: bool = True
    output_block: bool = True
    warn_suffix: str = "如涉及人身安全或心理危机，请及时联系当地公安机关或心理援助热线。"


@dataclass
class AuthConfig:
    enabled: bool = True
    db_path: str = "data/auth.db"
    session_ttl_s: int = 28800
    bootstrap_user: str = "admin"
    bootstrap_password: str = ""
    # 自助注册总开关。默认开，因为「普通用户能注册」是身份系统的基本能力；
    # 但私有化部署常常只要一个管理员，所以必须能不重启地关掉（env 亦可覆盖）。
    # 关掉时 POST /api/auth/register 直接 403，且**不消耗**任何限流桶。
    allow_register: bool = True
    # 注册时的默认角色。只允许 REGISTERABLE_ROLES 里的非管理角色：
    # 一个开放注册的实例，config 写错一个词就等于把管理台交出去。
    register_role: str = "user"
    password_min_len: int = 8
    # 并发会话上限：超出时踢掉**最旧**的一条。0 在这里不表示「不限」——
    # 那会让一台被撞库的实例无限累积会话行；要「不限」请设一个很大的值。
    max_sessions_per_user: int = 10
    # 闲置超时（秒）：0 = 不启用（保持旧行为：只看绝对过期时间）。
    # >0 时 now - last_seen_at 超过该值即视为过期，绝对过期时间仍然有效。
    session_idle_timeout_s: int = 0
    # 登录/匿名 Cookie 是否带 Secure（仅 HTTPS 下发送）。
    # 默认 False = 与改动前行为逐位一致，因为本地开发跑 http://127.0.0.1，
    # 带 Secure 的 Cookie 会被浏览器丢弃，登录会当场失效。
    # 线上（Render 等强制 HTTPS 的平台）必须置 1，见 deploy/render.yaml。
    cookie_secure: bool = False


@dataclass
class GuardConfig:
    """运营闸门：限流、日配额、并发、熔断。

    限流是进程内单实例的，多 worker 部署时各算各的，需要换 Redis 令牌桶。
    """

    enabled: bool = True
    rpm: int = 12                 # 每 owner 每分钟请求数
    burst: int = 4                # 每 owner 令牌桶容量
    ip_rpm: int = 30              # 每 IP 每分钟请求数（防换 Cookie 绕过）
    ip_burst: int = 10
    daily_requests: int = 200     # 每 owner 每日问答次数
    daily_tokens: int = 2_000_000 # 每 owner 每日 token 额度
    max_concurrency: int = 4      # 全局同时进行的问答数
    breaker_failures: int = 5
    breaker_cooldown_s: float = 60.0
    acquire_timeout_s: float = 2.0


@dataclass
class PricingConfig:
    """成本口径：单价为 0 表示不计价，接口返回 priced=false。"""

    input_per_1k: float = 0.0     # 元 / 千 input token，0 表示不计价
    output_per_1k: float = 0.0
    currency: str = "CNY"


@dataclass
class ObservabilityConfig:
    """监控平台的采集与存储参数。

    enabled=False 时观测层整体退化为 no-op（不建库、不写盘），
    用于压测与「只想跑问答」的场景；默认开启，因为监控平台与问答同进程启动。
    """

    enabled: bool = True
    db_path: str = "data/observability.db"
    # 单条输入/输出落库上限。超过即截断并标记，避免一条超长 prompt 把库撑爆。
    max_body_chars: int = 20000
    # 外部调用是否记录输入输出正文；关掉只留元数据（模型、耗时、token、状态码）
    record_payload: bool = True
    # 观测数据保留天数，配合 scripts/init_obs_db.py --prune 使用；0 表示不清理
    retain_days: int = 30


@dataclass
class Config:
    corpus: CorpusConfig = field(default_factory=CorpusConfig)
    retrieval: RetrievalConfig = field(default_factory=RetrievalConfig)
    loop: LoopConfig = field(default_factory=LoopConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    nvidia: NvidiaConfig = field(default_factory=NvidiaConfig)
    verify: VerifyConfig = field(default_factory=VerifyConfig)
    observability: ObservabilityConfig = field(default_factory=ObservabilityConfig)
    security: SecurityConfig = field(default_factory=SecurityConfig)
    auth: AuthConfig = field(default_factory=AuthConfig)
    safety: SafetyConfig = field(default_factory=SafetyConfig)
    guard: GuardConfig = field(default_factory=GuardConfig)
    pricing: PricingConfig = field(default_factory=PricingConfig)

    @property
    def index_path(self) -> Path:
        return ROOT / self.corpus.index_dir / "articles.jsonl"

    @property
    def bm25_path(self) -> Path:
        return ROOT / self.corpus.index_dir / "bm25.pkl"

    @property
    def vectors_path(self) -> Path:
        return ROOT / self.corpus.index_dir / "vectors.npy"

    @property
    def db_path(self) -> Path:
        return ROOT / self.corpus.index_dir / "corpus.db"


class ConfigError(ValueError):
    """配置不合法。

    这类错误必须在启动期暴露：配置写错的表现为「系统照常运行、但行为不是你要的」，
    比直接崩溃难查一个数量级——你不会收到任何报错，只会看到结果不对。
    """


def _field_types(dc: Any) -> dict[str, Any]:
    """取 dataclass 字段的真实类型。

    本模块用了 `from __future__ import annotations`，field.type 是字符串字面量，
    必须经 get_type_hints 解析后才能做 isinstance 判断。
    """
    try:
        return get_type_hints(type(dc))
    except Exception:  # noqa: BLE001  解析失败退化为「不做类型校验」，不阻断启动
        return {}


def _coerce(path: str, value: Any, expected: Any) -> Any:
    """校验类型并返回可安全赋值的值。

    int 字段收 10.0 时转成 10 而不是原样存入：top_k 若留成 float，
    下游 `hits[:top_k]` 会抛 TypeError——校验通过但运行期崩，比不校验更糟。
    """
    if expected is bool:
        if not isinstance(value, bool):
            raise ConfigError(f"{path} 需要布尔值（true/false），实际为 {type(value).__name__}：{value!r}")
        return value
    if expected is int:
        if isinstance(value, bool):
            raise ConfigError(f"{path} 需要整数，实际为布尔值：{value!r}")
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        raise ConfigError(f"{path} 需要整数，实际为 {type(value).__name__}：{value!r}")
    if expected is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"{path} 需要数字，实际为 {type(value).__name__}：{value!r}")
        return float(value)
    if expected is str:
        if not isinstance(value, str):
            raise ConfigError(f"{path} 需要字符串，实际为 {type(value).__name__}：{value!r}")
        return value
    return value


def _apply(obj: Any, data: dict, path: str = "") -> None:
    """把 YAML 覆盖到 dataclass。未知键与类型不符一律报错。

    早期实现对未知键 `continue`，于是把 verify.max_refs 写成 verify.max_ref 时，
    系统不报错、静默用默认值跑完全程——这正是「配置改了但不生效」的成因。
    """
    types = _field_types(obj)
    known = {f.name for f in fields(obj)}
    for k, v in (data or {}).items():
        full = f"{path}.{k}" if path else k
        if k not in known:
            hint = get_close_matches(k, sorted(known), n=1, cutoff=0.6)
            suggest = f"，是否想写 {path + '.' if path else ''}{hint[0]}？" if hint else ""
            raise ConfigError(f"未知配置项 {full}{suggest}")
        cur = getattr(obj, k)
        if is_dataclass(cur) and isinstance(v, dict):
            _apply(cur, v, full)
            continue
        expected = types.get(k)
        setattr(obj, k, _coerce(full, v, expected) if expected is not None else v)


def _env_number(env: str, cast: type, current: Any) -> Any:
    """读数值型环境变量。写错就报错，不静默回退默认值。

    早期实现 `except ValueError: pass`，于是 `CIVIL_QA_MAX_TOKENS=16k`
    会安静地退回 16384——你以为调小了输出，其实没生效。
    """
    raw = os.getenv(env)
    if not raw:
        return current
    try:
        return cast(raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"环境变量 {env}={raw!r} 无法转换为 {cast.__name__}") from exc


def _load_dotenv() -> None:
    """极简 .env 加载：不引入 python-dotenv，避免为了六行配置多一个依赖。

    只接受 KEY=VALUE，忽略注释与空行；已存在的环境变量优先，不覆盖。
    """
    p = ROOT / ".env"
    if not p.exists():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def validate_config(cfg: Config) -> None:
    """跨字段与取值校验。只拦「一定跑不对」的配置，不干涉风格偏好。

    刻意不校验 verify.max_refs / guard.daily_requests / observability.retain_days
    —— 它们的 0 表示「不限」，是合法用法。
    """
    minimums = (
        ("corpus.expected_total", cfg.corpus.expected_total, 1),
        ("retrieval.top_k", cfg.retrieval.top_k, 1),
        ("retrieval.rrf_k", cfg.retrieval.rrf_k, 1),
        ("loop.max_turns", cfg.loop.max_turns, 1),
        ("loop.max_plan_queries", cfg.loop.max_plan_queries, 1),
        ("llm.max_tokens", cfg.llm.max_tokens, 1),
        ("llm.context_window", cfg.llm.context_window, 1),
        ("guard.rpm", cfg.guard.rpm, 1),
        ("guard.max_concurrency", cfg.guard.max_concurrency, 1),
        ("safety.max_question_chars", cfg.safety.max_question_chars, 1),
        ("safety.max_answer_chars", cfg.safety.max_answer_chars, 1),
    )
    for path, value, minimum in minimums:
        if value < minimum:
            raise ConfigError(f"{path} 必须 >= {minimum}，当前为 {value}")

    if cfg.loop.wall_time_s <= 0:
        raise ConfigError(f"loop.wall_time_s 必须 > 0，当前为 {cfg.loop.wall_time_s}")

    if cfg.llm.max_tokens > cfg.llm.max_tokens_cap:
        raise ConfigError(
            f"llm.max_tokens({cfg.llm.max_tokens}) 超过 llm.max_tokens_cap"
            f"({cfg.llm.max_tokens_cap})，服务端会直接拒绝该请求"
        )

    # 身份层：这些值写错的表现是「注册永远失败」「会话立刻失效」或「一登录就踢掉自己」，
    # 都属于「照常运行但行为不是你要的」，必须在启动期暴露。
    if cfg.auth.password_min_len < 6:
        raise ConfigError(f"auth.password_min_len 必须 >= 6，当前为 {cfg.auth.password_min_len}")
    if cfg.auth.max_sessions_per_user < 1:
        raise ConfigError(
            f"auth.max_sessions_per_user 必须 >= 1，当前为 {cfg.auth.max_sessions_per_user}"
        )
    if cfg.auth.session_idle_timeout_s < 0:
        raise ConfigError(
            f"auth.session_idle_timeout_s 必须 >= 0（0 表示不启用），当前为 {cfg.auth.session_idle_timeout_s}"
        )
    if cfg.auth.session_ttl_s <= 0:
        raise ConfigError(f"auth.session_ttl_s 必须 > 0，当前为 {cfg.auth.session_ttl_s}")
    # 注册默认角色必须是可注册集合内的非管理角色。放在启动期而不是注册请求里，
    # 是因为写错时「打不开注册页」比「某个时刻才发现注册出来的账号是管理员」安全得多。
    from .auth.rbac import REGISTERABLE_ROLES

    if cfg.auth.register_role not in REGISTERABLE_ROLES:
        raise ConfigError(
            f"auth.register_role 只能是 {sorted(REGISTERABLE_ROLES)} 之一，"
            f"当前为 {cfg.auth.register_role!r}"
        )


def load_config(path: str | Path | None = None) -> Config:
    _load_dotenv()
    cfg = Config()
    p = Path(path) if path else DEFAULT_CONFIG
    if p.exists():
        raw = p.read_text(encoding="utf-8")
        try:
            data = yaml.safe_load(raw) or {}
        except yaml.YAMLError as exc:
            raise ConfigError(f"配置文件 {p} 不是合法 YAML：{exc}") from exc
        if not isinstance(data, dict):
            raise ConfigError(f"配置文件 {p} 顶层必须是映射（key: value），实际为 {type(data).__name__}")
        _apply(cfg, data)
    # 环境变量优先级最高，便于实验期切模型而不改文件
    cfg.nvidia.api_key = (os.getenv("NVIDIA_API_KEY") or cfg.nvidia.api_key).strip()
    cfg.llm.api_key = (os.getenv("CIVIL_QA_API_KEY") or cfg.llm.api_key or cfg.nvidia.api_key).strip()
    cfg.llm.base_url = os.getenv("CIVIL_QA_BASE_URL", cfg.llm.base_url)
    cfg.llm.model = os.getenv("CIVIL_QA_MODEL", cfg.llm.model)
    cfg.llm.provider = os.getenv("CIVIL_QA_PROVIDER", cfg.llm.provider)
    # 协议风格入口（`api_style`，是「协议」不是「供应商名」）：openai | gemini。
    #
    # 为什么非有不可（2026-11-15 实测）：`build_driver` 的分派条件是
    # `cfg.llm.api_style == "gemini"`（driver.py:391），而 `CIVIL_QA_PROVIDER` 映射的是
    # `llm.provider`（上面那行）——**两个不同字段**。于是 `CIVIL_QA_PROVIDER=gemini`
    # 实测仍返回 OpenAIDriver，Gemini 通道事实上无法通过环境变量选中。
    #
    # 默认关：未设 `CIVIL_QA_API_STYLE` 时整段不执行，装配行为逐位等于改动前。
    style_env = (os.getenv("CIVIL_QA_API_STYLE") or "").strip().lower()
    if style_env:
        if style_env not in {"openai", "gemini"}:
            raise ConfigError(
                f"CIVIL_QA_API_STYLE 只能是 openai / gemini，收到 {style_env!r}"
            )
        cfg.llm.api_style = style_env
    if str(getattr(cfg.llm, "api_style", "openai")).strip().lower() == "gemini":
        # 密钥按风格回落：显式 `CIVIL_QA_API_KEY` 优先，其次 `GEMINI_API_KEY`。
        # 不回落就会把上面注入的 NVIDIA key 发给 Google 端点（必然 401），
        # 而症状看起来像「远端故障」而不是「配置错」——同一类坑本项目已归档多次。
        cfg.llm.api_key = (
            os.getenv("CIVIL_QA_API_KEY") or os.getenv("GEMINI_API_KEY") or cfg.llm.api_key
        ).strip()
        # `base_url` / `model` 也必须跟着风格走，否则请求会打到别家端点。
        #
        # 这里**不能**用「环境变量是否为空」来判断「用户是否显式指定」——
        # 实测踩到：`.env` 里本来就写着 CIVIL_QA_BASE_URL / CIVIL_QA_MODEL（NVIDIA 的值），
        # 于是 `CIVIL_QA_API_STYLE=gemini` 时两者都被判成「用户显式指定」而不覆盖，
        # 结果请求发到 `https://integrate.api.nvidia.com/v1/interactions`（必然 404），
        # 模型名还是 nvidia/nemotron-3.5-bolt-e4b（Google 不认识）。
        # 症状看起来像「远端故障」，与真实原因（配置错位）隔了一层。
        #
        # 改用**内容判定**：选了 gemini 之后，只要端点不是 Google 的、模型不是 gemini 系列，
        # 就说明这两个值本来属于别家 provider，一律换成 Google 的默认值。
        # 用户若真要用自定义 Google 端点/模型，显式写成含 generativelanguage 的地址
        # 或 gemini 开头的模型名即可，不会被这条覆盖。
        if "generativelanguage.googleapis.com" not in (cfg.llm.base_url or ""):
            cfg.llm.base_url = GEMINI_DEFAULT_BASE_URL
        if not (cfg.llm.model or "").strip().lower().startswith("gemini"):
            cfg.llm.model = GEMINI_DEFAULT_MODEL
    cfg.llm.referer = os.getenv("CIVIL_QA_REFERER", cfg.llm.referer)
    cfg.llm.app_name = os.getenv("CIVIL_QA_APP_NAME", cfg.llm.app_name)
    cfg.llm.timeout_s = _env_number("CIVIL_QA_TIMEOUT", float, cfg.llm.timeout_s)
    # 上下文窗口与请求参数：100 万 token 由 llm.context_window 统一定义；
    # max_tokens 只约束输出，不随窗口等比放大（输出无限增大只会拖慢验收）
    for env, attr, cast in (
        ("CIVIL_QA_CONTEXT_WINDOW", "context_window", int),
        ("CIVIL_QA_MAX_TOKENS", "max_tokens", int),
        ("CIVIL_QA_TOP_P", "top_p", float),
    ):
        setattr(cfg.llm, attr, _env_number(env, cast, getattr(cfg.llm, attr)))
    reasoning = os.getenv("CIVIL_QA_REASONING")
    if reasoning is not None:
        cfg.llm.reasoning = reasoning.strip().lower() in {"1", "true", "yes", "on"}
    disable_thinking = os.getenv("CIVIL_QA_DISABLE_THINKING")
    if disable_thinking is not None:
        cfg.llm.disable_thinking = disable_thinking.strip().lower() in {"1", "true", "yes", "on"}

    # 镜像预置两套模型。原开关和 OFFLINE 仍有最终决定权。
    if os.getenv("CIVIL_QA_RETRIEVAL_PROFILE") == "onnx":
        from .retrieval.onnx_local import EMBED, RANK

        cfg.retrieval.vector_backend = cfg.retrieval.rerank_backend = "onnx"
        cfg.retrieval.vector_model = EMBED.repo
        cfg.retrieval.rerank_model = RANK.repo
        # 量化中文精排模型在 100 题开发集上的独立校准值，其他后端沿用原权重。
        cfg.retrieval.rerank_weight = _env_number("CIVIL_QA_ONNX_RERANK_WEIGHT", float, 0.15)
        if not 0 <= cfg.retrieval.rerank_weight <= 1:
            raise ConfigError("CIVIL_QA_ONNX_RERANK_WEIGHT 必须在 0 到 1 之间")
        # 本机清理版语料与 ONNX 向量必须配套，不能无声退回共享的旧索引。
        onnx_index = os.getenv("CIVIL_QA_ONNX_INDEX_DIR", "").strip()
        if onnx_index:
            location = (ROOT / onnx_index).resolve()
            if not all((location / name).is_file() for name in ("articles.jsonl", "bm25.pkl", "corpus.db")):
                raise ConfigError("CIVIL_QA_ONNX_INDEX_DIR 缺少本地索引文件")
            cfg.corpus.index_dir = str(location)

    # embed / rerank 独立开关：无网络或无额度时可退回 BM25-only，不影响主链路
    for env, attr in (("CIVIL_QA_VECTOR", "vector_enabled"), ("CIVIL_QA_RERANK", "rerank_enabled")):
        raw = os.getenv(env)
        if raw is not None:
            setattr(cfg.retrieval, attr, raw.strip().lower() in {"1", "true", "yes", "on"})
    if os.getenv("CIVIL_QA_EMBED_MODEL"):
        cfg.nvidia.embed_model = os.environ["CIVIL_QA_EMBED_MODEL"]
    if os.getenv("CIVIL_QA_RERANK_MODEL"):
        cfg.nvidia.rerank_model = os.environ["CIVIL_QA_RERANK_MODEL"]

    # F2（加深重排）env 覆盖：**默认仍是 30**。
    # 依据 `app/config.py:41-46` 的实测记录：候选 20→30 时 30 题分层 R@10 由 0.6450
    # 升到 0.6763（确有 gold 落在 RRF 第 21–30 名），再往上 40/60 无增益、只白付
    # 延迟与额度。加开覆盖的目的是让「30 vs 50」的对照走配置而非改代码，
    # 见 `docs/specs/优化方案与优先级-2026-11-24.md` 的 F2 与
    # `scripts/rerank_candidates_ab.py`；收益必须由 R@10/MRR 前后对比证明。
    cfg.retrieval.rerank_candidates = _env_number(
        "CIVIL_QA_RERANK_CANDIDATES", int, cfg.retrieval.rerank_candidates
    )

    # 离线开关：测试与 demo 不依赖任何外部端点（pytest 由 conftest 注入）
    if (os.getenv("CIVIL_QA_OFFLINE") or "").strip().lower() in {"1", "true", "yes", "on"}:
        cfg.retrieval.vector_enabled = False
        cfg.retrieval.rerank_enabled = False

    # 观测层开关与库路径：压测/单测时置 CIVIL_QA_OBS=0 即可完全不落盘
    obs_env = os.getenv("CIVIL_QA_OBS")
    if obs_env is not None:
        cfg.observability.enabled = obs_env.strip().lower() in {"1", "true", "yes", "on"}
    if os.getenv("CIVIL_QA_OBS_DB"):
        cfg.observability.db_path = os.environ["CIVIL_QA_OBS_DB"]
    cfg.observability.max_body_chars = _env_number(
        "CIVIL_QA_OBS_MAX_BODY", int, cfg.observability.max_body_chars
    )
    cfg.auth.bootstrap_user = os.getenv("CIVIL_QA_ADMIN_USER", cfg.auth.bootstrap_user)
    cfg.auth.bootstrap_password = os.getenv("CIVIL_QA_ADMIN_PASSWORD", cfg.auth.bootstrap_password)
    cfg.auth.db_path = os.getenv("CIVIL_QA_AUTH_DB", cfg.auth.db_path)
    auth_switch = os.getenv("CIVIL_QA_AUTH")
    if auth_switch is not None:
        cfg.auth.enabled = auth_switch.strip().lower() not in {"0", "false", "no", "off"}
    # 注册开关：只有显式设置才改变默认（默认开）。
    register_switch = os.getenv("CIVIL_QA_AUTH_ALLOW_REGISTER")
    if register_switch is not None:
        cfg.auth.allow_register = register_switch.strip().lower() not in {"0", "false", "no", "off"}
    if os.getenv("CIVIL_QA_AUTH_REGISTER_ROLE"):
        cfg.auth.register_role = os.environ["CIVIL_QA_AUTH_REGISTER_ROLE"].strip()
    cfg.auth.password_min_len = _env_number(
        "CIVIL_QA_AUTH_PASSWORD_MIN_LEN", int, cfg.auth.password_min_len
    )
    cfg.auth.max_sessions_per_user = _env_number(
        "CIVIL_QA_AUTH_MAX_SESSIONS", int, cfg.auth.max_sessions_per_user
    )
    cfg.auth.session_idle_timeout_s = _env_number(
        "CIVIL_QA_AUTH_IDLE_TIMEOUT", int, cfg.auth.session_idle_timeout_s
    )
    cookie_switch = os.getenv("CIVIL_QA_COOKIE_SECURE")
    if cookie_switch is not None:
        cfg.auth.cookie_secure = cookie_switch.strip().lower() not in {"0", "false", "no", "off"}
    pii_switch = os.getenv("CIVIL_QA_MASK_PII")
    if pii_switch is not None:
        cfg.security.mask_pii = pii_switch.strip().lower() not in {"0", "false", "no", "off"}
    safety_switch = os.getenv("CIVIL_QA_SAFETY")
    if safety_switch is not None:
        cfg.safety.enabled = safety_switch.strip().lower() not in {"0", "false", "no", "off"}
    # 运营闸门开关与阈值：单测默认关闸（conftest 注入），用例自己显式打开
    guard_switch = os.getenv("CIVIL_QA_GUARD")
    if guard_switch is not None:
        cfg.guard.enabled = guard_switch.strip().lower() not in {"0", "false", "no", "off"}
    for env, attr, cast in (
        ("CIVIL_QA_GUARD_RPM", "rpm", int),
        ("CIVIL_QA_GUARD_BURST", "burst", int),
        ("CIVIL_QA_GUARD_IP_RPM", "ip_rpm", int),
        ("CIVIL_QA_GUARD_IP_BURST", "ip_burst", int),
        ("CIVIL_QA_GUARD_DAILY_REQUESTS", "daily_requests", int),
        ("CIVIL_QA_GUARD_DAILY_TOKENS", "daily_tokens", int),
        ("CIVIL_QA_GUARD_CONCURRENCY", "max_concurrency", int),
        ("CIVIL_QA_GUARD_BREAKER_FAILURES", "breaker_failures", int),
        ("CIVIL_QA_GUARD_BREAKER_COOLDOWN", "breaker_cooldown_s", float),
    ):
        setattr(cfg.guard, attr, _env_number(env, cast, getattr(cfg.guard, attr)))
    validate_config(cfg)
    return cfg
