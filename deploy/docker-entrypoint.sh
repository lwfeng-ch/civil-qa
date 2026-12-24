#!/usr/bin/env bash
# 容器入口：确保索引存在 → 起 uvicorn。
#
# 本地量化模式在构建期预计算向量，运行时只生成 BM25 和 SQLite。
# 以下为传统 NVIDIA 模式的启动策略：
#   1) `data/index/*` 在 .gitignore 里，索引是「可由语料重建」的派生产物；
#      把它塞进镜像等于把派生数据升格为源码，重建流程一旦改动两边就会不一致。
#   2) BM25-only 建库实测 2.9 秒（3154 条 / 12MB 产物，2026-12-15 本机），
#      相比拉取 25MB 向量文件的镜像层，启动期构建更省镜像体积。
#   3) 有 NVIDIA_API_KEY 时 ingest 会额外构建向量索引（约 8-10 分钟，见
#      reports/扩语料-2026-11-14.md §9.3），**不适合每次冷启动**，故默认跳过；
#      要带向量请用 BUILD_VECTORS=1 在构建或首次部署时显式开启。
set -euo pipefail

# APP_ROOT 只为可测试性存在：容器里恒为 /app；在本机用 bash 直接跑同一份脚本
# 做冒烟测试时改指到临时目录，行为与容器内逐字一致（不复制出第二份逻辑）。
cd "${APP_ROOT:-/app}"

need_index=0
for f in articles.jsonl bm25.pkl corpus.db; do
  [ -f "data/index/$f" ] || need_index=1
done

if [ -f data/index/articles.jsonl ] && [ -f data/index/bm25.pkl ] && [ ! -e data/index/corpus.db ]; then
  echo "[entrypoint] 复用预建法条和 BM25，仅创建 SQLite 语料库"
  python -m scripts.prepare_corpus sqlite
elif [ "$need_index" = "1" ]; then
  echo "[entrypoint] 基础索引缺失，开始构建…"
  if [ "${CIVIL_QA_RETRIEVAL_PROFILE:-}" = "onnx" ]; then
    # 预建向量独立于临时 SQLite。禁止把 ingest 的临时开关传给服务进程。
    CIVIL_QA_VECTOR=0 python -m app.cli ingest
    echo "[entrypoint] 基础索引就绪，服务将读取镜像内的本地模型和向量"
  elif [ "${BUILD_VECTORS:-0}" = "1" ] && [ -n "${NVIDIA_API_KEY:-}" ]; then
    echo "[entrypoint] BUILD_VECTORS=1 且存在 NVIDIA_API_KEY，将额外构建向量索引"
    python -m app.cli ingest
  else
    export CIVIL_QA_VECTOR=0
    python -m app.cli ingest
    echo "[entrypoint] 建库完成 (BM25-only)"
  fi
else
  echo "[entrypoint] 索引已就绪，跳过建库"
fi

echo "[entrypoint] 启动 uvicorn :${PORT}（provider=${CIVIL_QA_PROVIDER:-openai}）"
exec python -m uvicorn app.api.server:app \
  --host 0.0.0.0 \
  --port "${PORT}" \
  --proxy-headers \
  --forwarded-allow-ips=* \
  --timeout-keep-alive 75
