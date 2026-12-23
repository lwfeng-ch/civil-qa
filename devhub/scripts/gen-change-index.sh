#!/usr/bin/env bash
#
# gen-change-index.sh —— 生成《变更总表.md》
#
# 作用：扫描 tasks/ 目录下所有变更单，汇总成全局视图。
#
# 设计原则：**变更单是唯一的状态来源，本表只是一个视图。**
#          所以本表永远可以删掉重新生成，不存在"两份状态不同步"的问题。
#
# 用法：  ./devhub/scripts/gen-change-index.sh
#

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# 脚本随 devhub/scripts/ 一起分发：上一级就是文档根（devhub/）
HUB_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

TASKS_DIR="$HUB_DIR/tasks"
OUT="$HUB_DIR/变更总表.md"

if [ ! -d "$TASKS_DIR" ]; then
  echo "错误：找不到目录 $TASKS_DIR" >&2
  echo "      期望布局：<项目根>/devhub/tasks/ 与 <项目根>/devhub/scripts/" >&2
  exit 1
fi

# ---------------------------------------------------------------- 字段提取
#
# 统一从 markdown 表格行「| 键 | 值 |」里取值。
# 容错：键与值两侧的 ** 加重与空白会被忽略，因此 | 状态 | 和 | **状态** | 都能匹配。

table_value() {
  awk -F'|' -v key="$2" '
    {
      k = $2
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", k)
      gsub(/\*/, "", k)
      if (k == key) {
        v = $3
        gsub(/\*/, "", v)
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", v)
        print v
        exit
      }
    }
  ' "$1"
}

# 枚举值清洗：截断到第一个左括号。
# 变更单的值里常带补充说明（如「**L3 重要**（涉及表结构）」），
# 视图列只应显示枚举本身，不应把说明一起带进表格。
clean_enum() {
  sed -e 's/（.*$//' -e 's/(.*$//' | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//'
}

# 从「### F4」到「### F5」之间提取数据行，输出「| 来源单号 | 问题 | 严重度 | 归宿 |」
get_issues() {
  awk -v id="$1" '
    /^#+[[:space:]]*F4/ { inF4 = 1; next }
    /^#+[[:space:]]*F5/ { inF4 = 0 }
    inF4 && /^\|/ {
      if ($0 ~ /^\|[[:space:]]*#?[[:space:]]*\|/) next
      if ($0 ~ /^\|[-: ]+\|/)                     next
      if ($0 ~ /^#+/)                             next
      n = split($0, a, "|")
      if (n < 5) next
      q = a[3]; s = a[4]; p = a[5]
      gsub(/\*/, "", q); gsub(/\*/, "", s); gsub(/\*/, "", p)
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", q)
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", s)
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", p)
      if (q == "" || q ~ /^（.*）$/) next
      print "| " id " | " q " | " s " | " p " |"
    }
  ' "$2"
}

# 文件最后修改日期
get_mtime() {
  date -r "$1" +%Y-%m-%d 2>/dev/null \
    || stat -c %y "$1" 2>/dev/null | cut -d' ' -f1 \
    || echo "—"
}

# ---------------------------------------------------------------- 主循环

TMP_IN="$(mktemp)"; TMP_PENDING="$(mktemp)"; TMP_DONE="$(mktemp)"
TMP_CANCEL="$(mktemp)"; TMP_ISSUES="$(mktemp)"; TMP_REL="$(mktemp)"; TMP_ITR="$(mktemp)"
TMP_IDS="$(mktemp)"
cleanup() { rm -f "$TMP_IN" "$TMP_PENDING" "$TMP_DONE" "$TMP_CANCEL" "$TMP_ISSUES" "$TMP_REL" "$TMP_ITR" "$TMP_IDS"; }
trap cleanup EXIT

TOTAL=0
# 用 find 而非 glob，以便将来 tasks/ 按年份分子目录时无需改脚本
while IFS= read -r -d '' f; do

  TOTAL=$((TOTAL + 1))

  id="$(table_value "$f" "变更编号")"
  title="$(table_value "$f" "变更标题")"
  status="$(table_value "$f" "状态" | clean_enum)"
  # 级别取首个字段，丢掉「重要」这类中文后缀
  level="$(table_value "$f" "变更级别" | clean_enum | awk '{print $1}')"
  itr="$(table_value "$f" "目标迭代" | clean_enum)"
  owner="$(table_value "$f" "提出人 / 日期")"
  accepted="$(table_value "$f" "验收人 / 日期")"
  # D2「改动点进度」「功能进度」与 D4「下一步要做」
  # L1 没有 D2，其进度写在 D4 的「已完成改动点」——两个键都认，否则 L1 在总表里恒为 —
  progress="$(table_value "$f" "改动点进度")"
  [ -z "$progress" ] && progress="$(table_value "$f" "已完成改动点")"
  funcprog="$(table_value "$f" "功能进度")"
  next_step="$(table_value "$f" "下一步要做")"
  # 迭代容量靠它汇总（人天）——没有它，容量硬闸只能靠人工跨单相加
  est="$(table_value "$f" "预估总工作量" | grep -oE '^[0-9]+([.][0-9]+)?' || true)"
  # ⛔ 不把「没填预估」静默当 0 —— 它是 0.9 容量**硬闸**的输入，悄悄清零 = 硬闸失效
  est_missing=""
  [ -z "$est" ] && { est="0"; est_missing="1"; }
  issues="$(get_issues "$id" "$f")"
  # 只数**待办**：归宿为「当场解决 / 不处理」的已了结，不计入（表头据此写「遗留(待办)」）
  issue_count="$(printf '%s' "$issues" | awk -F'|' '/^\|/{v=$5; gsub(/^[[:space:]]+|[[:space:]]+$/,"",v); if (v !~ /当场解决|不处理/) n++} END{print n+0}' || true)"
  mtime="$(get_mtime "$f")"

  [ -z "$id" ]        && id="$(basename "$f" .md)"
  printf '%s\t%s\n' "$id" "$(basename "$f")" >> "$TMP_IDS"
  [ -z "$title" ]     && title="（未填写）"
  [ -z "$status" ]    && status="未知"
  [ -z "$level" ]     && level="—"
  [ -z "$itr" ]       && itr="待定"
  [ -z "$progress" ]  && progress="—"
  [ -z "$funcprog" ]  && funcprog="—"
  [ -z "$owner" ]     && owner="—"
  [ -z "$accepted" ]  && accepted="—（未验收）"
  [ -z "$next_step" ] && next_step="—"

  # 按迭代汇总用（预估缺失写 `?`，别让聚合把它当 0）
  if [ -n "$est_missing" ]; then est_cell="?"; else est_cell="$est"; fi
  printf '| %s | %s | %s | %s | %s |\n' "$itr" "$id" "$title" "$status" "$est_cell" >> "$TMP_ITR"

  case "$status" in
    进行中)
      printf '| %s | %s | %s | %s | %s | %s | %s | %s |\n' \
        "$id" "$title" "$level" "$itr" "$funcprog" "$progress" "$mtime" "$next_step" >> "$TMP_IN" ;;
    待确认|草稿|挂起)
      # 三态（等人或等事）归「待确认」桶（那枚举由 check-change.sh 的 [1] 段守着）
      printf '| %s | %s | %s | %s | %s | %s | %s | %s |\n' \
        "$id" "$title" "$level" "$itr" "$status" "$funcprog" "$progress" "$next_step" >> "$TMP_PENDING" ;;
    已上线|已回滚)
      printf '| %s | %s | %s | %s | %s | %s | %s | %s |\n' \
        "$id" "$title" "$level" "$itr" "$status" "$accepted" "$progress" "${issue_count}" >> "$TMP_DONE" ;;
    已取消)
      printf '| %s | %s | %s | %s |\n' "$id" "$title" "$level" "$owner" >> "$TMP_CANCEL" ;;
    *)
      # `*` 是兜底，**必须留在最后一个分支**：状态不在 0.6 枚举内时归「待确认」桶
      # （那枚举由 check-change.sh 的 [1] 段守着）。
      # ⛔ 排在具体分支**之前**会把它们变成**死代码**：已上线/已回滚/已取消的单被静默归进
      #    「待确认」桶，而本表「六、按迭代汇总」仍按状态把它们算作「已完成」→ 同一份输出两节自相矛盾。
      printf '| %s | %s | %s | %s | %s | %s | %s | %s |\n' \
        "$id" "$title" "$level" "$itr" "$status" "$funcprog" "$progress" "$next_step" >> "$TMP_PENDING" ;;
  esac

  [ -n "$issues" ] && printf '%s\n' "$issues" >> "$TMP_ISSUES"

  # 变更单之间的关系（跳过硬编码的"无"与模板占位）
  rel="$(table_value "$f" "关联变更单")"
  case "$rel" in
    ""|"无"|"—"|"-"|"（"*) ;;        # 空 / 显式"无" / 以（开头 = 模板占位符
    *) printf '| %s | %s |\n' "$id" "$rel" >> "$TMP_REL" ;;
  esac
done < <(find "$TASKS_DIR" \( -name 'TASK-*.md' -o -name 'task-info.md' \) -type f -print0 2>/dev/null | sort -z)

# ---------------------------------------------------------------- 重号检查
#
# 变更总表靠编号做关联与回溯，重号会让两份记录互相污染。
# 检出重号 → 拒绝出表（退出码 2），不产出可能已被污染的总表。

DUP="$(cut -f1 "$TMP_IDS" | sort | uniq -d)"
if [ -n "$DUP" ]; then
  echo "❌ 检测到重复的变更编号：" >&2
  while IFS= read -r d; do
    [ -z "$d" ] && continue
    echo "   $d  ← 出现在：" >&2
    awk -F'\t' -v k="$d" '$1==k {print "        " $2}' "$TMP_IDS" >&2
  done <<< "$DUP"
  echo "   编号必须唯一且永不复用（见 devhub/流程契约.md 0.12）。修好后重跑。" >&2
  exit 2
fi

# ---------------------------------------------------------------- 输出

{
  echo "# 变更总表"
  echo
  echo "> ⚠️ **本文件由脚本自动生成，请勿手工编辑。**"
  echo "> 生成命令：\`./devhub/scripts/gen-change-index.sh\`"
  echo "> 数据源：\`tasks/TASK-…/task-info.md\`（**存量单** \`tasks/TASK-*.md\` 同样计入）—— **变更单是唯一的状态来源，本表只是视图。**"
  echo
  echo "| 生成时间 | 变更单总数 |"
  echo "|---|---|"
  echo "| $(date '+%Y-%m-%d %H:%M') | $TOTAL |"
  echo
  echo "---"
  echo
  echo "## 一、进行中"
  echo
  if [ -s "$TMP_IN" ]; then
    echo "| 变更号 | 标题 | 级别 | 迭代 | 功能进度 | 改动点 | 更新 | 下一步 |"
    echo "|---|---|---|---|---|---|---|---|"
    cat "$TMP_IN"
  else
    echo "_无_"
  fi
  echo
  echo "## 二、待确认 / 草稿 / 挂起（等人或等事）"
  echo
  if [ -s "$TMP_PENDING" ]; then
    echo "| 变更号 | 标题 | 级别 | 迭代 | 状态 | 功能进度 | 改动点 | 下一步 |"
    echo "|---|---|---|---|---|---|---|---|"
    cat "$TMP_PENDING"
  else
    echo "_无_"
  fi
  echo
  echo "## 三、已完成"
  echo
  if [ -s "$TMP_DONE" ]; then
    echo "| 变更号 | 标题 | 级别 | 迭代 | 状态 | 验收人/日期 | 改动点 | 遗留(待办) |"
    echo "|---|---|---|---|---|---|---|---|"
    cat "$TMP_DONE"
  else
    echo "_无_"
  fi
  if [ -s "$TMP_CANCEL" ]; then
    echo
    echo "**已取消（不再跟进）**"
    echo
    echo "| 变更号 | 标题 | 级别 | 提出人/日期 |"
    echo "|---|---|---|---|"
    cat "$TMP_CANCEL"
  fi
  echo
  echo "## 四、遗留问题汇总"
  echo
  echo "> **规则**：遗留问题三个归宿 —— **当场解决** / **升级为独立的新变更单** / **不处理（须写原因）**。"
  echo "> 「遗留(待办)」列只数**尚未了结**的（归宿为「新变更单」或未填）；已当场解决/已标不处理的不计。"
  echo
  if [ -s "$TMP_ISSUES" ]; then
    echo "| 来源变更号 | 问题 | 严重度 | 归宿 |"
    echo "|---|---|---|---|"
    cat "$TMP_ISSUES"
  else
    echo "_无_"
  fi
  echo
  echo "## 五、变更单之间的关系"
  echo
  if [ -s "$TMP_REL" ]; then
    echo "| 变更号 | 关联变更单 |"
    echo "|---|---|"
    cat "$TMP_REL"
  else
    echo "_无_"
  fi
  echo
  echo "## 六、按迭代汇总"
  echo
  echo "> 看板模式（迭代填\"待定\"）时本节可忽略；Scrum 模式用它看每期交付情况。"
  echo
  if [ -s "$TMP_ITR" ]; then
    echo "| 迭代 | 变更数 | 进行中 | 已完成 | 待确认 | 预估合计(人天) | 变更单 |"
    echo "|---|---|---|---|---|---|---|"
    awk -F'|' '
      {
        itr=$2; id=$3; st=$5; est=$6
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", itr)
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", id)
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", st)
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", est)
        if (itr == "") itr = "待定"
        if (!(itr in seen)) { seen[itr] = 1; order[++n] = itr }
        total[itr]++
        if (est == "?") miss[itr]++
        else if (est ~ /^[0-9]+([.][0-9]+)?$/) sum[itr] += est
        if (st == "进行中")              ing[itr]++
        else if (st == "已上线" || st == "已回滚") done[itr]++
        else                              pend[itr]++
        list[itr] = (list[itr] == "" ? id : list[itr] ", " id)
      }
      END {
        for (i = 1; i <= n; i++) {
          k = order[i]
          ss = sprintf("%g", sum[k]+0)
          if (miss[k]+0 > 0) ss = "≥" ss
          printf "| %s | %d | %d | %d | %d | %s | %s |\n", \
                 k, total[k], ing[k]+0, done[k]+0, pend[k]+0, ss, list[k]
          if (miss[k]+0 > 0) printf "\n> ⚠️ **缺预估**：迭代 %s 有 %d 张单未填「预估总工作量」——**容量硬闸无法核对**（上表该迭代的「预估合计」只是下界）。\n", k, miss[k]
        }
      }
    ' "$TMP_ITR"
    echo
    echo "> 「预估合计(人天)」用于核对迭代容量硬闸（见 \`流程契约.md\` 0.9）——**超过容量就必须拒绝新变更**。"
  else
    echo "_无_"
  fi
  echo
  echo "---"
  echo
  echo "_生成于 $(date '+%Y-%m-%d %H:%M:%S')_"
} > "$OUT"

echo "✅ 已生成：$OUT"
echo "   变更单总数：$TOTAL"

# ---------------------------------------------------------------- 迭代收尾提示
#
# 台账最容易「只写不读」：写了没人看，下个迭代照样踩。
# 这里补一个机械触发——某迭代的变更**全部终态**、但《迭代记录》里**还没有它的段落**
# → 说明这个迭代该收尾了。**只提示，不阻断出表。**

ITER_LOG="$HUB_DIR/迭代记录.md"
if [ -f "$ITER_LOG" ] && [ -s "$TMP_ITR" ]; then
  DONE_ITERS="$(awk -F'|' '
    {
      itr=$2; st=$5
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", itr)
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", st)
      if (itr == "" || itr == "待定") next          # 看板模式不算迭代
      if (!(itr in seen)) { seen[itr]=1; order[++n]=itr }
      total[itr]++
      if (st == "已上线" || st == "已回滚" || st == "已取消") fin[itr]++
    }
    END { for (i=1;i<=n;i++) { k=order[i]; if (fin[k] == total[k]) print k } }
  ' "$TMP_ITR")"

  MISS=""
  while IFS= read -r it; do
    [ -z "$it" ] && continue
    # 迭代号后面必须紧跟非字母数字（空格 / 换行 /（ 等），避免 2026-S5 误命中 2026-S51
    grep -qE "^#+[[:space:]]*${it}([^0-9A-Za-z]|\$)" "$ITER_LOG" || MISS="$MISS $it"
  done <<< "$DONE_ITERS"

  if [ -n "$MISS" ]; then
    echo
    echo "⚠️  以下迭代的变更已全部终态，但《迭代记录》里还没有它们的段落："
    for it in $MISS; do echo "     - $it"; done
    echo "    → 该收尾了：① 先读上一迭代的「团队回顾」与「下迭代重点」"
    echo "               ② 在 devhub/迭代记录.md 追加本迭代一段"
    echo "               ③ 改进项按「两个归宿」处理（写进项目规范 / 标注不采纳）"
  fi
fi
