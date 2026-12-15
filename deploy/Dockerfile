# 民法典智能问答系统 · 通用容器镜像
#
# 设计前提（实测，2026-12-15，见 docs/specs/2026-12-15-免费部署平台选型与落地.md §1）：
#   - 单进程 uvicorn 同时承载 /api 与 web/dist（FastAPI 直接 StaticFiles + SPA fallback）
#   - 启动期需要：语料索引（articles.jsonl / bm25.pkl / corpus.db / vectors.npz）
#     与三个可写 SQLite（sessions.db / auth.db / observability.db）
#   - 服务本身只用相对路径 data/*，因此镜像里数据目录固定在 /app/data
#
# 为什么不用 slim 之外的精简：jieba 首次导入要读 5MB 词典并建前缀树，
# 用 alpine 会拉不到 glibc 版 numpy wheel；debian-slim + 预编译 wheel 最省事。
FROM python:3.11-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONIOENCODING=utf-8 \
    LANG=C.UTF-8 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# build-essential 只在装依赖时需要；jieba/numpy 有 wheel，保留最小集即可
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential curl \
 && rm -rf /var/lib/apt/lists/*

# 依赖先于源码拷贝，改代码不触发重装（缓存层）
COPY requirements.txt constraints.txt ./
RUN pip install -r requirements.txt -c constraints.txt && apt-get purge -y build-essential && apt-get autoremove -y

COPY pyproject.toml config.yaml ./
COPY app ./app
COPY scripts ./scripts

# 前端产物：CI 里先在宿主机构建好 web/dist 再进镜像。
# scripts/build_web.py 是为 Windows 中文路径准备的 workaround，容器内直接 npm ci && npm run build。
COPY web/dist ./web/dist

# 语料与索引：
#   语料（data/raw/**）随镜像走，约 2.2MB，保证 ingest 可复现；
#   索引（data/index/**）由 entrypoint 首次启动时构建（BM25-only 约 3 秒），
#   这样镜像不必包含 25MB 的 vectors.npz，也不会把二进制入库。
COPY data/raw ./data/raw

COPY deploy/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
# 兜底去 CRLF：即使 .gitattributes 没生效（例如有人从 Windows 直接 scp 文件、
# 或 CI 的 core.autocrlf 被改），也要保证容器内这个脚本能被 exec。
# 实测事故：CRLF 的脚本会让容器 Exit 127，报 "env: 'bash\r': No such file or directory"，
# 而构建阶段一切正常，只有真跑容器才暴露。
RUN sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh \
 && chmod +x /usr/local/bin/docker-entrypoint.sh \
 && head -1 /usr/local/bin/docker-entrypoint.sh | grep -q '^#!/usr/bin/env bash$' \
 && echo "entrypoint 换行符与 shebang 校验通过"

# 非 root 运行（HF Spaces 强制 uid 1000，其它平台也建议）
RUN useradd -m -u 1000 appuser && mkdir -p /app/data/index /app/logs && chown -R appuser:appuser /app
USER appuser

ENV PORT=8000 \
    CIVIL_QA_TRACE_DIR=/app/logs \
    CIVIL_QA_SESSIONS_DB=/app/data/sessions.db \
    CIVIL_QA_AUTH_DB=/app/data/auth.db \
    CIVIL_QA_OBS_DB=/app/data/observability.db

EXPOSE 8000

# 平台会用自己的健康检查覆盖；本地 docker run 也有一个可用探针
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD curl -fsS "http://127.0.0.1:${PORT}/api/ready" || exit 1

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
