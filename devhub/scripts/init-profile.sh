#!/usr/bin/env bash
#
# init-profile.sh —— 本机环境配置的初始化 / 补填
#
# 作用：把 templates/dev-profile-template.md 落到 `.claude/conventions/dev-profile.md`，
#      能自动扫描的字段就地填掉，扫不到的原样留 `[待补充]` 给人工。
#
# 用法：  bash devhub/scripts/init-profile.sh [--file <路径>] [--dry-run]
# 返回码：0 = 成功（含"已就绪，无需改动"）；2 = 参数 / 环境错误
#
# 自动扫描：dev.user←whoami · JDK←$JAVA_HOME 否则 which java 的目录
#          Maven←$MAVEN_HOME 否则 which mvn · Node.js←which node · 项目根←git 顶层目录 否则 pwd
# 不扫描（保留 [待补充]）：dev.name / 源码根 / 日志目录 / 代码模板目录 / 启动命令 / 服务地址 / 测试账号位置 / 凭据位置
#
# ⛔ 设计约束（改这个脚本前先读）：
#   1. **幂等**；⛔ **绝不覆盖已有的非空值**；⛔ **绝不删除任何行**（只做字段级替换）
#   2. 「字段已存在」判据 = 字段名在**全文件范围**内已有非空值（不跨小节推断）
#   3. **小节齐不齐是一道前置闸**：模板里任一小节在目标文件中缺失 → **整个文件不动**，
#      只在汇总里报告「小节缺失」（绝不重建、绝不半途补一半）
#   4. `--dry-run` → 只打印，一行都不写
#   5. **项目根相对自身解析**（scripts/../..），不裸写宿主路径
#
# ⚠️ 本脚本开了 set -o pipefail：**禁止写 `... | grep -q`**。
#    grep -q 一旦命中就提前退出，上游随即收到 SIGPIPE 被杀，管道退出码被提升为 141 →
#    判断永远看到"假"。本脚本一律「先取变量、再判」。

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HUB_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
ROOT="$(cd "$HUB_DIR/.." && pwd)"

TEMPLATE="$HUB_DIR/templates/dev-profile-template.md"
TARGET="$ROOT/.claude/conventions/dev-profile.md"
DRY=0

usage() {
  cat <<'USAGE'
用法：
  bash init-profile.sh [--file <路径>] [--dry-run]

默认目标：<项目根>/.claude/conventions/dev-profile.md（项目根 = 本脚本的上两级）
--dry-run：只打印将要做什么，一行都不写

退出码：0 成功 / 2 参数或环境错误
USAGE
  exit 2
}

die() { printf '❌ %s\n' "$*" >&2; exit 2; }

while [ $# -gt 0 ]; do
  case "$1" in
    --file)    [ $# -ge 2 ] || die "--file 缺少参数"; TARGET="$2"; shift 2 ;;
    --dry-run) DRY=1; shift ;;
    -h|--help) usage ;;
    *) die "未知参数：$1（-h 看用法）" ;;
  esac
done

[ -f "$TEMPLATE" ] || die "模板缺失：$TEMPLATE"

if [ -e "$TARGET" ] && [ ! -f "$TARGET" ]; then
  die "目标不是普通文件（是目录？）：$TARGET"
fi

# ── 自动扫描 ────────────────────────────────────────────────
# ⛔ 值一律走环境变量传给 awk（ENVIRON），不走 `awk -v`——`-v` 会解释 `\` 转义，
#    Windows 路径（C:\Server\Java）会被吃掉反斜杠。

scan_dir_of() {  # 取某个可执行文件所在目录
  local p="$1" d=""
  [ -n "$p" ] || return 0
  d="$(cd "$(dirname "$p")" 2>/dev/null && pwd)" || return 0
  printf '%s' "${d:-}"
}

SCAN_USER="$(whoami 2>/dev/null || true)"

if [ -n "${JAVA_HOME:-}" ]; then SCAN_JDK="$JAVA_HOME"
else SCAN_JDK="$(scan_dir_of "$(command -v java 2>/dev/null || true)")"; fi

if [ -n "${MAVEN_HOME:-}" ]; then SCAN_MAVEN="$MAVEN_HOME"
else SCAN_MAVEN="$(scan_dir_of "$(command -v mvn 2>/dev/null || true)")"; fi

SCAN_NODE="$(scan_dir_of "$(command -v node 2>/dev/null || true)")"

SCAN_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || true)"
[ -n "$SCAN_ROOT" ] || SCAN_ROOT="$(pwd)"

# ── Markdown 表格字段的读 / 写（只动「值」列，行内其余原样）────────

get_field() {  # get_field <字段名> <文件>
  awk -v f="\`$1\`" '
    BEGIN { FS = "|" }
    NF >= 4 {
      k = $2; gsub(/^[ \t]+|[ \t]+$/, "", k)
      if (k == f) { v = $3; gsub(/^[ \t]+|[ \t]+$/, "", v); print v; exit }
    }' "$2"
}

set_field() {  # set_field <字段名> <新值> <文件>   —— 新值经 ENVIRON 传入
  local tmp
  tmp="$(mktemp)"
  VALUE="$2" awk -v f="\`$1\`" '
    BEGIN { FS = "|"; OFS = "|" }
    NF >= 4 {
      k = $2; gsub(/^[ \t]+|[ \t]+$/, "", k)
      if (k == f) { $3 = " `" ENVIRON["VALUE"] "` "; print; next }
    }
    { print }' "$3" > "$tmp" && mv "$tmp" "$3"
}

# 数「还有多少字段没填」——⛔ 只看**表格行的「值」列**（第 2 列）。
# 模板头部正文里就写着「`[待补充]` 是未填充标记」这句说明；全文件 grep 会把它算进去，
# 于是计数永远多 1、而且"填完了"也数不出 0（端到端验收抓到过）。
count_ph() {  # count_ph <文件>
  awk 'BEGIN { FS = "|" }
       /^\|/ && NF >= 4 { if (index($3, "[待补充]") > 0) c++ }
       END { print c + 0 }' "$1"
}

# ── 准备待写内容 ────────────────────────────────────────────

WORK="$(mktemp)"
trap 'rm -f "$WORK" "$WORK.tmp" 2>/dev/null' EXIT

FRESH=0
if [ -f "$TARGET" ]; then
  cp "$TARGET" "$WORK"
else
  cp "$TEMPLATE" "$WORK"
  FRESH=1
fi

BEFORE="$(count_ph "$WORK")"

# ── 前置闸：模板里的小节必须都在 ────────────────────────────

MISSING=""
while IFS= read -r sec; do
  [ -n "$sec" ] || continue
  hit="$(grep -cxF -- "$sec" "$WORK" || true)"
  [ "${hit:-0}" -ge 1 ] || MISSING="$MISSING $sec"
done <<EOF
$(grep -E '^## ' "$TEMPLATE")
EOF

if [ -n "$MISSING" ]; then
  printf 'ℹ️  目标文件的小节不齐 —— **本脚本不动它**（绝不重建、也绝不半途补一半）：\n'
  printf '    %s\n' "$TARGET"
  printf '    小节缺失：%s\n' "$MISSING"
  printf '    ⛔ 请手工补齐这些小节标题后重跑；或删掉整个文件重来（会丢已填的值）。\n'
  exit 0
fi

# ── 逐字段补缺（已有的非空值一律不动）──────────────────────

FILLED=0
fill() {  # fill <字段名> <扫描值>
  local f="$1" v="$2" cur=""
  [ -n "$v" ] || return 0
  cur="$(get_field "$f" "$WORK")"
  case "$cur" in
    ''|*'[待补充]'*) set_field "$f" "$v" "$WORK"; FILLED=$((FILLED + 1)) ;;
    *) : ;;
  esac
}

fill 'dev.user' "$SCAN_USER"
fill 'JDK'      "$SCAN_JDK"
fill 'Maven'    "$SCAN_MAVEN"
fill 'Node.js'  "$SCAN_NODE"
fill '项目根'   "$SCAN_ROOT"

AFTER="$(count_ph "$WORK")"

# ── 汇总 ────────────────────────────────────────────────────

printf '本机环境配置：%s\n' "$TARGET"
printf '模板：%s\n\n' "$TEMPLATE"

if [ "$FRESH" -eq 1 ]; then
  printf '  目标不存在 → 从模板新建\n'
else
  printf '  目标已存在 → 只补缺，已有的值一律不动\n'
fi
printf '  自动填入 %s 项；`[待补充]` %s → %s 处待人工填写\n' "$FILLED" "$BEFORE" "$AFTER"

if [ "$DRY" -eq 1 ]; then
  printf '\n（--dry-run：以上只是将要做的事，**一行都没写**。）\n'
  exit 0
fi

DEST_DIR="$(dirname "$TARGET")"
# ⛔ 目录不存在才建，建不出来就退 2——**不再补一次 `[ -d ]` 复查**：
#    mkdir 成功则必在、失败则已 die，那句是死代码。
if [ ! -d "$DEST_DIR" ]; then
  mkdir -p "$DEST_DIR" 2>/dev/null || die "建不了目录：$DEST_DIR"
fi

cp "$WORK" "$TARGET" || die "写不进去：$TARGET"
printf '\n✅ 已写入：%s\n' "$TARGET"

if [ "${AFTER:-0}" -gt 0 ]; then
  printf '   还有 %s 处 `[待补充]` 待人工填写 —— 填完跑 bash %s/scripts/check-profile.sh 复查。\n' "$AFTER" "$HUB_DIR"
fi
exit 0
