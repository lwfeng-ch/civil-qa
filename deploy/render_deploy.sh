#!/usr/bin/env bash
# 一条命令完成 Render 服务创建 + 环境变量注入 + 触发部署 + 冒烟验收。
#
# 前置（由用户完成，本脚本不代做）：
#   1. GitHub PAT 需含 read:packages（供 Render 拉取私有 GHCR 镜像）
#      或把 GHCR 包设为 public（Repo → Settings → 见 README 说明）
#   2. NVIDIA_API_KEY 用**轮换后**的新值
#   3. CIVIL_QA_ADMIN_PASSWORD 自定义强密码
#
# 用法（密钥只从环境变量读，不进命令行参数，避免 ps/shell history 泄漏）：
#   export RENDER_API_KEY=...
#   export GHCR_PAT=...
#   export GHCR_USER=lwfeng-ch
#   export NVIDIA_API_KEY=...
#   export CIVIL_QA_ADMIN_PASSWORD=...
#   bash deploy/render_deploy.sh
#
# 幂等：若同名服务已存在，复用其 id，不再重复创建。
set -euo pipefail

: "${RENDER_API_KEY:?缺少 RENDER_API_KEY}"
: "${NVIDIA_API_KEY:?缺少 NVIDIA_API_KEY（请用轮换后的新值）}"
: "${CIVIL_QA_ADMIN_PASSWORD:?缺少 CIVIL_QA_ADMIN_PASSWORD}"
: "${GHCR_PAT:?缺少 GHCR_PAT（需 read:packages 权限）}"
GHCR_USER="${GHCR_USER:-lwfeng-ch}"
OWNER_ID="${OWNER_ID:-tea-csp7r8rgbbvc73d1k2bg}"
IMAGE="${IMAGE:-ghcr.io/lwfeng-ch/civil-qa:latest}"
SERVICE_NAME="${SERVICE_NAME:-civil-qa}"
REGION="${REGION:-singapore}"
API="https://api.render.com/v1"

# 所有密钥走临时文件，不出现在命令行（ps 可见）与日志中
umask 077
TMPD="$(mktemp -d)"; trap 'rm -rf "$TMPD"' EXIT

# 认证头放入 0600 临时 curl 配置，不拼到 curl 命令参数中，避免被 ps 看到。
CURL_CONFIG="$TMPD/curl.conf"
printf 'header = "Authorization: Bearer %s"\n' "$RENDER_API_KEY" > "$CURL_CONFIG"
chmod 600 "$CURL_CONFIG"

api() {  # api METHOD PATH [BODY_FILE]
  local m="$1" p="$2" body="${3:-}"
  local args=(-sS --max-time 120 --config "$CURL_CONFIG" -X "$m" "$API$p")
  [ -n "$body" ] && args+=(-H "Content-Type: application/json" --data-binary "@$body")
  curl "${args[@]}" -w '\n%{http_code}'
}

echo "[1/6] 校验 Render 密钥"
out="$(api GET /owners?limit=1)"; code="$(tail -1 <<<"$out")"
[ "$code" = "200" ] || { echo "  Render 密钥无效 HTTP=$code"; exit 1; }
echo "  OK"

echo "[2/6] 注册 GHCR 凭据（供 Render 拉私有镜像）"
CAT=$(OWNER_ID="$OWNER_ID" GHCR_USER="$GHCR_USER" GHCR_PAT="$GHCR_PAT" python - <<'PY'
import json
import os

print(json.dumps({
    "ownerId": os.environ["OWNER_ID"],
    "name": "ghcr-civilqa",
    "registry": "GITHUB",
    "username": os.environ["GHCR_USER"],
    "authToken": os.environ["GHCR_PAT"],
}))
PY
)
printf '%s' "$CAT" > "$TMPD/rc.json"
out="$(api POST /registrycredentials "$TMPD/rc.json")"; code="$(tail -1 <<<"$out")"
RC_ID=""
if [ "$code" = "200" ] || [ "$code" = "201" ]; then
  RC_ID="$(sed -n '$d' <<<"$out" | grep -o '"id":"rgc-[a-z0-9]*"' | head -1 | cut -d'"' -f4)"
  echo "  已创建 $RC_ID"
else
  # 已存在同名则复用
  out2="$(api GET /registrycredentials?limit=20)"
  RC_ID="$(sed -n '$d' <<<"$out2" | grep -o '"id":"rgc-[a-z0-9]*"' | head -1 | cut -d'"' -f4)"
  echo "  创建返回 $code，复用已有 $RC_ID"
fi

echo "[3/6] 查找同名服务"
out="$(api GET "/services?limit=50")"
SVC_ID="$(sed -n '$d' <<<"$out" | tr '}' '\n' | grep "\"name\":\"$SERVICE_NAME\"" | grep -o '"id":"srv-[a-z0-9]*"' | head -1 | cut -d'"' -f4 || true)"

if [ -z "$SVC_ID" ]; then
  echo "  未找到，创建服务（Docker 镜像，free 计划）"
  cat > "$TMPD/svc.json" <<JSON
{"ownerID":"$OWNER_ID","type":"web_service","name":"$SERVICE_NAME",
 "image":{"ownerId":"$OWNER_ID","imagePath":"$IMAGE","registryCredentialId":"$RC_ID"},
 "serviceDetails":{"env":"image","plan":"free","region":"$REGION","healthCheckPath":"/api/ready"}}
JSON
  out="$(api POST /services "$TMPD/svc.json")"; code="$(tail -1 <<<"$out")"
  if [ "$code" != "201" ] && [ "$code" != "200" ]; then
    echo "  创建失败 HTTP=$code"; sed -n '$d' <<<"$out" | head -c 400; echo; exit 1
  fi
  SVC_ID="$(sed -n '$d' <<<"$out" | grep -o '"id":"srv-[a-z0-9]*"' | head -1 | cut -d'"' -f4)"
  echo "  已创建 $SVC_ID"
else
  echo "  复用已有 $SVC_ID"
fi

echo "[4/6] 写入环境变量（值只经文件传输，不回显）"
python - "$TMPD" <<'PY'
import json, os, sys
d = sys.argv[1]
env = [
    {"key": "NVIDIA_API_KEY", "value": os.environ["NVIDIA_API_KEY"]},
    {"key": "CIVIL_QA_ADMIN_PASSWORD", "value": os.environ["CIVIL_QA_ADMIN_PASSWORD"]},
    {"key": "CIVIL_QA_ADMIN_USER", "value": "admin"},
    {"key": "CIVIL_QA_COOKIE_SECURE", "value": "1"},      # Render 强制 HTTPS
    # 管理端的运行概况、作答明细、会话记录和模型调用都依赖观测层。
    # 免费档虽然没有持久盘，重启后数据会清空，但不能因此关闭观测层。
    {"key": "CIVIL_QA_OBS", "value": "1"},
    # GHCR 镜像由 deploy/Dockerfile 预建 ONNX 资源，和 Blueprint 路径保持一致。
    {"key": "CIVIL_QA_RETRIEVAL_PROFILE", "value": "onnx"},
    {"key": "CIVIL_QA_VECTOR", "value": "1"},
    {"key": "CIVIL_QA_RERANK", "value": "1"},
    {"key": "CIVIL_QA_GUARD_CONCURRENCY", "value": "8"},
    {"key": "CIVIL_QA_GUARD_IP_RPM", "value": "120"},
]
open(os.path.join(d, "env.json"), "w", encoding="utf-8").write(json.dumps(env))
print("  待写入变量:", ", ".join(e["key"] for e in env))
PY
out="$(api PUT "/services/$SVC_ID/env-vars" "$TMPD/env.json")"; code="$(tail -1 <<<"$out")"
[ "$code" = "200" ] || { echo "  写入失败 HTTP=$code"; sed -n '$d' <<<"$out" | head -c 300; exit 1; }
echo "  OK"

echo "[5/6] 触发部署"
out="$(api POST "/services/$SVC_ID/deploys" /dev/null)"; code="$(tail -1 <<<"$out")"
DEP_ID="$(sed -n '$d' <<<"$out" | grep -o '"id":"dep-[a-z0-9]*"' | head -1 | cut -d'"' -f4)"
echo "  deployId=$DEP_ID HTTP=$code"

echo "[6/6] 等待服务可用"
URL="https://${SERVICE_NAME}.onrender.com"
echo "  目标: $URL"
for i in $(seq 1 60); do
  c=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "$URL/api/health" || true)
  [ "$c" = "200" ] && { echo "  已可用（${i}0s 内）"; break; }
  sleep 10
done

echo
echo "验收命令（24 项全绿才算成功）："
echo "  CIVIL_QA_ADMIN_PASSWORD=... python scripts/deploy_smoke.py --base $URL --expect-articles 3100"
