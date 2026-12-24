"""NVIDIA NIM 客户端：embedding 与 reranking 两个端点。

统一走 Bearer 鉴权，密钥只从环境变量注入。三个实测差异是关键，照搬官方示例会失败：

1. **`extra_body` 是 OpenAI SDK 的语法糖**，SDK 会把它展开到请求顶层；
   裸 HTTP 请求若原样带上 `extra_body`，服务端返回
   `400 unknown field 'extra_body', expected one of ... input_type, modality, truncate ...`。
   因此这里把 `input_type / modality / truncate / dimensions` 直接放顶层。
2. **`modality` 必须与输入匹配**：纯文本传 `["text_image"]` 返回 422。
   本项目语料是纯文本，默认 `["text"]`；只有确实带图时才切成 `text_image`。
3. **rerank 返回 `{"rankings": [{"index", "logit"}]}`**，不是 OpenAI 的 `data[]` 结构，
   且分值是 logit（可负），需要单独解析。
4. **`500 service inference failed` 是模型侧故障，不是请求体错误**。实测（2026-10-23）：
   `nemotron-3.5-embed-8b` 恒失败、`nemotron-3.5-embed-1b` 间歇失败、`nemotron-3.5-embed-1b` 为当前默认（旧 3-embed-1b 于 2026-11-23 下线）。
   判断依据很明确——请求体缺 `input_type` 会返回 `400` 并指明字段名，
   而 500 说明已经进到推理阶段。换模型必须重建索引：不同模型的向量空间不兼容，
   **绝不能**在查询失败时自动换成另一个模型，那会得到「能算但无意义」的相似度。

embedding 与 chat 共用 OpenAI 兼容网关（`integrate.api.nvidia.com/v1`），
rerank 在独立域名（`ai.api.nvidia.com`），所以两个 base 分开配置。
"""
from __future__ import annotations

import time
from typing import Any, Sequence

import numpy as np

from . import consultation
from .config import NvidiaConfig

_RETRYABLE = {408, 409, 425, 429, 500, 502, 503, 504}


class NvidiaError(RuntimeError):
    """NVIDIA 端点调用失败。调用方应据此降级，而不是让主链路崩掉。"""


def _l2_normalize(arr: np.ndarray) -> np.ndarray:
    """检索用余弦相似度，入库前统一归一化；零向量原样返回避免除零。"""
    if arr.size == 0:
        return arr
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return (arr / norms).astype(np.float32)


def _retry_after(resp) -> float | None:
    raw = resp.headers.get("retry-after")
    if not raw:
        return None
    try:
        return min(float(raw), 30.0)
    except ValueError:
        return None


class NvidiaClient:
    def __init__(self, cfg: NvidiaConfig) -> None:
        self.cfg = cfg

    @property
    def available(self) -> bool:
        return bool(self.cfg.api_key)

    # ---------------- 底层 ----------------

    def _post(self, url: str, payload: dict[str, Any], timeout: float | None = None) -> dict:
        from .net import new_client
        from .observe.recorder import external_call

        if not self.cfg.api_key:
            raise NvidiaError("未配置 NVIDIA_API_KEY：请写入 .env 或设为环境变量")

        headers = {
            "Authorization": f"Bearer {self.cfg.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        # 端点即类型：embeddings 与 reranking 是两类不同的外部调用，监控里要分开统计
        kind = "embedding" if url.rstrip("/").endswith("/embeddings") else "rerank"
        last_err = ""
        upper = timeout or self.cfg.timeout_s
        if consultation.deadline():
            upper = min(upper, self.cfg.timeout_s)
        for attempt in range(max(1, self.cfg.max_retries)):
            if consultation.expired():
                raise TimeoutError("deadline_exceeded")
            try:
                with external_call(
                    f"nvidia.{kind}",
                    kind,
                    provider="nvidia",
                    model=str(payload.get("model") or ""),
                    endpoint=url,
                    method="POST",
                    request=payload,
                    meta={"attempt": attempt + 1},
                ) as call:
                    with new_client(consultation.bounded(upper)) as client:
                        r = client.post(
                            url, headers=headers, json=payload, **consultation.post_timeout(upper)
                        )
                    data: dict | None = None
                    error_text = ""
                    if r.status_code >= 400:
                        try:
                            error_text = r.text or ""
                        except Exception:  # pragma: no cover
                            error_text = ""
                        call.respond(
                            status_code=r.status_code,
                            body=error_text[:4000],
                            error=f"HTTP {r.status_code}",
                        )
                    else:
                        try:
                            data = r.json()
                        except Exception:
                            data = None
                        # 向量响应由记录器压缩成摘要，避免单次调用写入数 MB 浮点
                        call.respond(status_code=r.status_code, body=data if data is not None else "")

                if r.status_code in _RETRYABLE:
                    last_err = f"HTTP {r.status_code}: {error_text[:200]}"
                    if attempt < self.cfg.max_retries - 1:
                        time.sleep(consultation.bounded(_retry_after(r) or min(2 ** (attempt + 1), 12)))
                    continue

                if r.status_code >= 400:
                    # 4xx 多为请求体问题，重试无意义，直接抛出可读原因
                    raise NvidiaError(f"{url} -> HTTP {r.status_code}: {error_text[:300]}")
                if not isinstance(data, dict):
                    # 用普通异常而非 NvidiaError：解析失败属于可重试的瞬时问题
                    raise RuntimeError(f"{url} -> 响应非 JSON")
                return data
            except NvidiaError:
                raise
            except Exception as e:  # noqa: BLE001  网络类异常，指数退避重试
                if consultation.expired():
                    raise TimeoutError("deadline_exceeded") from e
                last_err = f"{type(e).__name__}: {e}"
                if attempt < self.cfg.max_retries - 1:
                    time.sleep(consultation.bounded(min(2 ** (attempt + 1), 8)))
        raise NvidiaError(f"调用失败（已重试 {self.cfg.max_retries} 次）: {last_err}{self._hint(last_err)}")

    @staticmethod
    def _hint(err: str) -> str:
        """把最常见的故障翻译成可执行的下一步，避免再去猜请求体或等远端恢复。

        实测（2026-11-07）三种「看起来像远端故障」的形态，其中两种根本不是远端的错：

        1. `500 service inference failed` —— 模型端不可用（换模型 / 重建索引）。
        2. `ConnectError: [SSL] UNEXPECTED_EOF_WHILE_READING` —— **本机 HTTP 代理**
           对 NVIDIA 域名不可用，不是端点抖动。
        3. `TypeError: 'str' object is not callable` —— 同样是代理导致：
           走代理时 httpx 内部代理处理把字符串当 callable。
           它看起来完全像代码 bug，但清空代理变量后立刻恢复（embed/rerank 均 200）。

        判据（可在现场 30 秒内确诊）：同一 URL/key/payload，
        `httpx trust_env=False` 返回 200 而 `trust_env=True` 失败 → 代理问题。
        """
        low = err.lower()
        if "service inference failed" in err:
            return (
                "\n  原因指向模型端不可用而非请求体：请求体缺字段会返回 400 并指明字段名，"
                "500 说明请求已进到推理阶段。请确认 nvidia.embed_model 为当前可用模型"
                "（2026-11-24 起为 nvidia/nemotron-3.5-embed-1b），换模型后重新执行 python -m app.cli ingest。"
            )
        if "unexpected_eof_while_reading" in low or "str' object is not callable" in err:
            return (
                "\n  ⚠ 该错误名为远端故障，实际多为**本机 HTTP 代理**对 NVIDIA 域名不可用："
                "代理端口开着、但 CONNECT 后 TLS 握手中断，httpx 遂抛出 SSL EOF 或 TypeError。"
                "\n  确诊：同一 URL/key/payload 用 `httpx trust_env=False` 能 200、`trust_env=True` 失败。"
                "\n  处置：跑批前清空 HTTP_PROXY / HTTPS_PROXY / ALL_PROXY（含小写共六项），"
                "或把 integrate.api.nvidia.com、ai.api.nvidia.com 加入 no_proxy。"
                "\n  注意：这会导致检索层整体降级为 BM25-only，务必先修好再跑任何实验数据。"
            )
        return ""

    # ---------------- embedding ----------------

    def _embed_batch(
        self,
        batch: Sequence[str],
        *,
        input_type: str,
        mode: str,
        images: Sequence[str] | None = None,
    ) -> list[list[float]]:
        payload: dict[str, Any] = {
            "model": self.cfg.embed_model,
            "input": list(batch),
            "encoding_format": "float",
            "input_type": input_type,
            "truncate": self.cfg.embed_truncate,
            "modality": [mode],
        }
        if self.cfg.embed_dimensions:
            payload["dimensions"] = int(self.cfg.embed_dimensions)
        if images:
            payload["images"] = list(images)

        data = self._post(f"{self.cfg.embed_base_url.rstrip('/')}/embeddings", payload)
        rows = data.get("data") or []
        if len(rows) != len(batch):
            raise NvidiaError(f"embedding 返回条数不符：期望 {len(batch)}，实际 {len(rows)}")
        rows.sort(key=lambda x: x.get("index", 0))
        return [row["embedding"] for row in rows]

    def embed(
        self,
        texts: Sequence[str],
        *,
        input_type: str = "passage",
        modality: str | None = None,
        images: Sequence[str] | None = None,
    ) -> np.ndarray:
        """返回 L2 归一化后的矩阵，行序与输入一致。

        input_type 必须区分：文档入库用 passage，查询用 query。
        两者混用会让查询向量与文档向量落在不同子空间，召回明显变差。

        实测单批 32 条约 29 秒，1260 条串行要 20 分钟，因此按批并发；
        并发度可配，过高会触发 429（客户端已按 Retry-After 退避）。
        """
        seq = list(texts)
        if not seq:
            return np.zeros((0, 0), dtype=np.float32)

        mode = (modality or self.cfg.embed_modality or "text").strip()
        if images and mode == "text":
            # 带图却声明纯文本会被服务端判为请求不合法，这里自动纠正
            mode = "text_image"

        batch_size = max(1, int(self.cfg.embed_batch))
        batches: list[tuple[list[str], list[str] | None]] = []
        for start in range(0, len(seq), batch_size):
            img = list(images[start : start + batch_size]) if images else None
            batches.append((seq[start : start + batch_size], img))

        workers = max(1, min(int(getattr(self.cfg, "embed_concurrency", 1) or 1), len(batches)))

        def _run(item: tuple[int, tuple[list[str], list[str] | None]]) -> tuple[int, list[list[float]]]:
            idx, (batch, img) = item
            try:
                return idx, self._embed_batch(batch, input_type=input_type, mode=mode, images=img)
            except NvidiaError as exc:
                # 2026-11-24：nemotron-3.5 系列带内容安全筛查，法律条文（性骚扰、虐待、
                # 家庭暴力等条款）会被**整批**拒绝——HTTP 422 "input rejected by
                # content safety screening"，一批 32 条全部失效，表现为「向量索引构建失败」。
                # 处置：批大小 >1 时逐条重试，被拒条以零向量占位（检索永不命中，
                # 该条只能靠 BM25 召回）；其余条正常入库。非内容筛查错误
                # （429/5xx/超时）原样抛出，不得吞掉真实故障。
                msg = str(exc)
                if len(batch) <= 1 or ("content safety" not in msg and "HTTP 422" not in msg):
                    raise
                rows: list[list[float] | None] = []
                dim = 0
                rejected = 0
                for i, text in enumerate(batch):
                    sub_img = [img[i]] if img else None
                    try:
                        one = self._embed_batch(
                            [text], input_type=input_type, mode=mode, images=sub_img
                        )
                        dim = len(one[0])
                        rows.append(one[0])
                    except NvidiaError:
                        rows.append(None)
                        rejected += 1
                if not dim:
                    # 整批都被拒：这不是「个别敏感条」，是模型/端点不可用，必须显式失败
                    raise
                print(
                    f"[!] embed 内容安全筛查跳过 {rejected}/{len(batch)} 条（零向量占位，仅 BM25 可召回）",
                    flush=True,
                )
                zero = [0.0] * dim
                return idx, [r if r is not None else zero for r in rows]

        if workers == 1:
            results = [_run(x) for x in enumerate(batches)]
        else:
            from concurrent.futures import ThreadPoolExecutor

            limit = consultation.deadline()

            def scoped_run(item):
                with consultation.worker_budget(limit):
                    return _run(item)

            with ThreadPoolExecutor(max_workers=workers) as pool:
                results = list(pool.map(scoped_run if limit else _run, enumerate(batches)))

        results.sort(key=lambda x: x[0])
        vectors = [row for _, rows in results for row in rows]
        return _l2_normalize(np.asarray(vectors, dtype=np.float32))

    # ---------------- reranking ----------------

    def rerank(
        self,
        query: str,
        passages: Sequence[dict[str, Any]],
        *,
        top_n: int | None = None,
    ) -> list[tuple[int, float]]:
        """返回 [(passage 下标, 相关性分值)]，按分值降序。

        passages 每项形如 {"text": ...}，需要多模态时追加 {"image": "data:image/...;base64,..."}，
        接口对 text 与 image 并存是支持的（官方示例即此结构）。
        """
        payload: dict[str, Any] = {
            "model": self.cfg.rerank_model,
            "query": {"text": query},
            "passages": list(passages),
        }
        # 该端点不接受 top_n（实测 400 extra_forbidden），裁剪必须在客户端做。
        # 保留方法签名里的 top_n 只是为了调用方语义清晰，这里不发给服务端。
        data = self._post(self.cfg.rerank_url, payload)
        raw = data.get("rankings") or data.get("data") or []

        parsed: list[tuple[int, float]] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            idx = item.get("index")
            score = item.get("logit", item.get("score"))
            if idx is None or score is None:
                continue
            parsed.append((int(idx), float(score)))
        if not parsed:
            raise NvidiaError(f"rerank 响应无法解析: {str(data)[:200]}")
        return sorted(parsed, key=lambda x: -x[1])
