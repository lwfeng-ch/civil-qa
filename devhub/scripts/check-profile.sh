#!/usr/bin/env bash
#
# check-profile.sh —— 本机环境配置「就绪度」自检
#
# 作用：开工前先确认 `.claude/conventions/dev-profile.md` 已经建好、且 `[待补充]` 已填实。
#      没填实的环境配置会让变更单 E2「验证方式」写不出可执行的步骤。
#
# 用法：  bash devhub/scripts/check-profile.sh [--file <路径>]
# 返回码：0 = 已就绪；1 = 仍有 `[待补充]`；4 = 文件不存在；2 = 参数 / 环境错误
#
# ⛔ 设计约束（改这个脚本前先读）：
#   1. **项目根是相对自身解析的**（scripts/../..），不裸写宿主路径——宿主改名/挪窝都不影响
#   2. **缺失不是错误**：文件不在 → 退 4 并给出初始化命令；调用方据此**软提示**，不阻断
#   3. 本脚本只查「建没建 + 填没填」——**内容好不好它判不了**
#
# ⚠️ 本脚本开了 set -o pipefail：**禁止写 `... | grep -q`**。
#    grep -q 一旦命中就提前退出，上游随即收到 SIGPIPE 被杀，管道退出码被提升为 141 →
#    判断永远看到"假"。本脚本一律「先取变量、再判」。

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HUB_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
ROOT="$(cd "$HUB_DIR/.." && pwd)"

TARGET="$ROOT/.claude/conventions/dev-profile.md"

usage() {
  cat <<'USAGE'
用法：
  bash check-profile.sh [--file <路径>]

默认目标：<项目根>/.claude/conventions/dev-profile.md（项目根 = 本脚本的上两级）

退出码：0 已就绪 / 1 仍有 [待补充] / 4 文件不存在 / 2 参数或环境错
USAGE
  exit 2
}

while [ $# -gt 0 ]; do
  case "$1" in
    --file) [ $# -ge 2 ] || { printf '❌ --file 缺少参数\n' >&2; usage; }; TARGET="$2"; shift 2 ;;
    -h|--help) usage ;;
    *) printf '❌ 未知参数：%s（-h 看用法）\n' "$1" >&2; usage ;;
  esac
done

echo "本机环境配置自检：$TARGET"
echo "项目根：$ROOT"
echo

if [ ! -e "$TARGET" ]; then
  printf 'ℹ️  还没建：%s\n' "$TARGET"
  printf '    建它：bash %s/scripts/init-profile.sh\n' "$HUB_DIR"
  printf '    （这只是提示 —— 本机环境配置缺失不阻断开工，回退《项目规范》附录 C 即可。）\n'
  exit 4
fi

if [ ! -f "$TARGET" ]; then
  printf '❌ 不是普通文件（是目录？）：%s\n' "$TARGET" >&2
  exit 2
fi

# ⛔ 只查**表格行的「值」列**（第 2 列），不查全文件——
#    模板头部正文里就写着「`[待补充]` 是未填充标记」这句说明，全文件 grep 会让
#    **填完所有字段后仍判未填 → 「已就绪」这一档永远不可达**（端到端验收抓到过）。
HITS="$(awk '
  BEGIN { FS = "|" }
  /^\|/ && NF >= 4 { if (index($3, "[待补充]") > 0) printf "%d:%s\n", NR, $0 }
  ' "$TARGET" 2>/dev/null || true)"

if [ -n "$HITS" ]; then
  printf '❌ 本机环境配置还有未填项（`[待补充]`）：\n\n'
  printf '%s\n' "$HITS"
  printf '\n'
  printf '    补它：手工填掉上面每一行；或跑 bash %s/scripts/init-profile.sh 把能自动扫描的补上。\n' "$HUB_DIR"
  printf '    （这只是提示 —— 本机环境配置没填完不阻断开工，回退《项目规范》附录 C 即可。）\n'
  exit 1
fi

printf '✅ 本机环境配置已就绪。\n'
printf '   ⚠️ 本脚本只查「建没建 + 填没填」；**内容对不对它判不了** —— 开工前请自己确认。\n'
exit 0
