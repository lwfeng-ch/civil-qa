#!/usr/bin/env bash
#
# check-change.sh —— 变更单机械校验
#
# 作用：把「人工检查清单」变成机械门禁。人会忘，脚本不会。
#
# 用法：  ./devhub/scripts/check-change.sh devhub/tasks/TASK-20261201-01-xxx/task-info.md
# 返回码：0 = 全部通过（含跳过）；1 = 有红；2 = 参数或环境错误
#
# 设计说明：只做**机械可判**的检查。语义判断（方案好不好、风险找全没有）不在这里。
#

set -uo pipefail

F="${1:-}"
if [ -z "$F" ] || [ ! -f "$F" ]; then
  echo "用法：$0 <变更单文件路径>" >&2
  exit 2
fi

# 任务目录：兼容两种布局
#   B 布局（新）    tasks/TASK-…/task-info.md   → 任务目录就是它所在的目录
#   存量布局（旧）  tasks/TASK-….md             → 任务目录是同名目录
D="${F%.md}"
if [ "$(basename "$F")" = "task-info.md" ]; then
  D="$(dirname "$F")"
fi
REC="$D/exec-trace-list.md"

FAIL=0
ok()   { printf '  ✅ %s\n' "$1"; }
ng()   { printf '  ❌ %s\n' "$1"; FAIL=1; }
skip() { printf '  ⏭  %s\n' "$1"; }

# ---------------------------------------------------------------- 取数工具

# 取表格行的值（| 键 | 值 |），去掉 ** 与两侧空白
tv() {
  awk -F'|' -v key="$2" '
    { k=$2; gsub(/^[[:space:]]+|[[:space:]]+$/, "", k); gsub(/\*/, "", k)
      if (k==key) { v=$3; gsub(/\*/, "", v); gsub(/^[[:space:]]+|[[:space:]]+$/, "", v); print v; exit } }' "$1"
}

# 区域数据行扫描器 —— 唯一的实现（`count_rows` / `filled_rows` / `has_content` 原本是三份拷贝）
#   $1=file $2=startRe $3=endRe
#   $4=firstCellRe  首格必须匹配它才计数（默认 `^` = 全都计）
#   $5=countList    "1" = 顺带把「编号列表项」也算作内容（段落式小节用）
#
# 判据：紧跟在非表格行之后的第一个表格行 = 表头；只含 | - : 与空白的行 = 分隔行。
# ⛔ 不跳过表头会把「| 项 | 内容 |」当成"已填"，让空段落误判为已填 —— 假绿灯。
# ⛔ 名列为空 = 模板占位行，不计。
scan_region() {
  awk -v s="$2" -v e="$3" -v fr="${4:-^}" -v cl="${5:-0}" '
    $0 ~ s { inR=1; prev=0; next }
    inR && $0 ~ e { exit }
    inR {
      if (cl == 1 && $0 ~ /^[0-9]+\.[[:space:]]*[^[:space:]]/) { c++; next }
      if ($0 ~ /^\|/) {
        if (prev == 0) { prev=1; next }
        if ($0 ~ /^\|[-: |]*\|[[:space:]]*$/) next
        n=split($0, a, "|"); if (n < 3) next
        cc=a[2]; gsub(/^[[:space:]]+|[[:space:]]+$/, "", cc); gsub(/\*/, "", cc)
        v=a[3]; gsub(/\*/, "", v); gsub(/^[[:space:]]+|[[:space:]]+$/, "", v)
        if (cc ~ fr && v != "") c++
        prev=1
      } else { prev=0 }
    }
    END { print c+0 }' "$1"
}

count_rows()  { scan_region "$1" "$2" "$3" "$4"; }     # 首格匹配 $4
filled_rows() { scan_region "$1" "$2" "$3" "^"; }      # 首格不限
has_content() { scan_region "$1" "$2" "$3" "^" 1; }    # 顺带计编号列表项

BASENAME="$(basename "$F")"
echo "校验：$BASENAME"
echo

# ---------------------------------------------------------------- 区域边界
#
# 两份模板（L1 简版 / L2-L3 完整版）段落层级一致，但**相邻小节不同**：
#   完整版 A4 之后是 A5；简版 A4 之后直接进入 D 段。
# 因此结束边界用 ERE 择一，不要写死单个标题。

R_A3='^### A3'; E_A3='^### A4'
# ⛔ A9「人确认」落在 A 段末尾。L1 单按 0.4 会删掉 A5~A8，A9 就紧贴 A4 ——
#    结束边界不排掉它，A9 的表行会被算成 A4 的内容（A4 空也判「已填」= 假绿灯）。
R_A4='^### A4'; E_A4='^### A5|^### A9|^## D.'
R_B4='^### B4'; E_B4='^### B5'
R_D1='^### D1'; E_D1='^### D[24]'
R_E4='^### E4'; E_E4='^### E5|^## F.'
R_E5='^### E5'; E_E5='^## F.'
R_C='^## C.'

# ---------------------------------------------------------------- 级别与状态

LEVEL="$(tv "$F" "变更级别" | grep -oE 'L[123]' | head -1 || true)"
STATUS="$(tv "$F" "状态" | sed -e 's/（.*$//' -e 's/(.*$//' -e 's/[[:space:]]*$//')"

# 模板版本：V1.13 起 A0/A9 进必填；更早（或无该行）的单是存量单 —— 豁免并提示。
# ⛔ 判据方向反了会让新单静默失效（A0/A9 永不判红）——见设计 2026-12-02 §9。
# ⛔ 「模板版本」**不进** [1] 头部必填字段：进了会让每张存量单当场变红，与「不追改」冲突。
TPL_VER="$(tv "$F" "模板版本")"
LEGACY="$(awk -v v="$TPL_VER" 'BEGIN{
  if (v=="") { print 1; exit }
  gsub(/^[^0-9]*/,"",v); n=split(v,p,"."); maj=p[1]+0; min=(n>1?p[2]+0:0);
  if (v=="" ) { print 0; exit }
  print (maj>1 || (maj==1 && min>=13)) ? 0 : 1 }')"

# ---------------------------------------------------------------- 1 头部必填

echo "[1] 头部必填字段"
for k in "变更编号" "变更标题" "状态" "变更级别" "目标迭代"; do
  v="$(tv "$F" "$k")"
  if [ -n "$v" ]; then ok "$k = $v"; else ng "$k 缺失"; fi
done

# 状态必须是 流程契约.md 0.6 定义的 7 个枚举值之一。
# 否则 gen-change-index.sh 的兜底分支会把它静默归入「待确认」桶 —— 状态说谎还看不出来。
case "$STATUS" in
  ""|草稿|待确认|进行中|挂起|已上线|已回滚|已取消) ;;
  *) ng "状态「$STATUS」不在 流程契约.md 0.6 的枚举内（草稿/待确认/进行中/挂起/已上线/已回滚/已取消）" ;;
esac

if [ "$STATUS" = "已上线" ]; then
  acc="$(tv "$F" "验收人 / 日期")"
  case "$acc" in
    ""|*"必须"*|*未验收*) ng "状态为「已上线」但「验收人 / 日期」未填" ;;
    *) ok "验收人 / 日期 = $acc" ;;
  esac

  # 放行凭据按级别不同：L1 无 E3，以「验收人 / 日期」为凭（上面已校验）
  if [ "$LEVEL" = "L1" ]; then
    skip "L1 无 E3，放行以「验收人 / 日期」为凭"
  else
    app="$(tv "$F" "上线审批人 / 日期")"
    case "$app" in
      ""|*"必须"*) ng "状态为「已上线」但 E3「上线审批人 / 日期」未填" ;;
      *) ok "上线审批人 / 日期 = $app" ;;
    esac
  fi

  e5="$(filled_rows "$F" "$R_E5" "$E_E5")"
  if [ "$e5" -gt 0 ]; then
    ok "E5 执行结果已填"
  else
    ng "状态为「已上线」但 E5 执行结果为空——无证据不许放行"
  fi
fi
echo

# ---------------------------------------------------------------- 2 规模红线

echo "[2] 规模红线"
NF_F="$(awk -v s="$R_A3" -v e="$E_A3" '
  $0 ~ s { inR=1; prev=0; next }
  inR && $0 ~ e { exit }
  inR {
    if ($0 ~ /^\|/) {
      if (prev == 0) { prev=1; next }
      if ($0 ~ /^\|[-: |]*\|[[:space:]]*$/) next
      n=split($0, a, "|"); if (n < 3) { prev=1; next }
      c=a[2]; gsub(/^[[:space:]]+|[[:space:]]+$/, "", c); gsub(/\*/, "", c)
      v=a[3]; gsub(/\*/, "", v); gsub(/^[[:space:]]+|[[:space:]]+$/, "", v)
      if (c ~ /^F[0-9]+$/ && v != "") {
        # ⛔ 只计「本单交付」的功能：批次2 及以后的功能会被拆成新变更单，
        #    若仍计入本单，拆单后本单行数不减 → 红灯永远解不掉（自锁）。
        b=a[8]; gsub(/\*/, "", b); gsub(/^[[:space:]]+|[[:space:]]+$/, "", b)
        if (b == "" || b ~ /批次1/) cnt++
      }
      prev=1
    } else { prev=0 }
  }
  END { print cnt+0 }' "$F")"
ND_C="$(count_rows "$F" "$R_D1" "$E_D1" '^[0-9]+$')"

if [ "$LEVEL" = "L1" ]; then
  skip "L1 只交付一件事，无需功能清单（A3）"
elif [ "$NF_F" -eq 0 ]; then
  ng "A3 功能清单为空或没标交付批次（A3 是 L2/L3 都必须填的段）"
elif [ "$NF_F" -gt 10 ]; then
  ng "本单交付功能数 $NF_F > 10 —— 把后续批次拆成新变更单（标为批次2 及以后的行不计入本单）"
else
  ok "本单交付功能数 $NF_F ≤ 10"
fi

if [ "$ND_C" -eq 0 ]; then
  case "$STATUS" in
    草稿|待确认|挂起|"") skip "D1 尚未拆分（状态「$STATUS」，未到 D 段）" ;;
    *) ng "D1 改动点清单为空（状态已是「$STATUS」，改动点必须有清单）" ;;
  esac
elif [ "$ND_C" -gt 50 ]; then
  ng "改动点 $ND_C > 50 —— 必须拆成多个变更单"
else
  ok "改动点 $ND_C ≤ 50"
fi
echo

# ---------------------------------------------------------------- 3 B4 ↔ D1 闭环

echo "[3] B4 需同步修改的地方 ↔ D1 改动点"
if [ "$LEVEL" = "L1" ]; then
  skip "L1 免 B 段"
elif ! grep -qE "$R_B4" "$F"; then
  ng "L2/L3 必须填 B 段影响分析，但本变更单没有 B4 小节"
elif [ "$ND_C" -eq 0 ]; then
  skip "D1 尚未拆分，本项在 D 段之后才有意义（跳过）"
else
  # ⛔ 闭环必须是「双向」的：B4 的每一行不仅要有「对应改动点」，
  #    该编号还必须**真实存在于 D1**。只判非空的话，填 #99 也能过——那是半开的闭环。
  D1IDS="$(awk -v s="$R_D1" -v e="$E_D1" '
    $0 ~ s { inR=1; prev=0; next }
    inR && $0 ~ e { exit }
    inR {
      if ($0 ~ /^\|/) {
        if (prev == 0) { prev=1; next }
        if ($0 ~ /^\|[-: |]*\|[[:space:]]*$/) next
        n=split($0, a, "|"); if (n < 3) next
        c=a[2]; gsub(/^[[:space:]]+|[[:space:]]+$/, "", c); gsub(/\*/, "", c)
        v=a[3]; gsub(/\*/, "", v); gsub(/^[[:space:]]+|[[:space:]]+$/, "", v)
        if (c ~ /^[0-9]+$/ && v != "") print c
        prev=1
      } else { prev=0 }
    }' "$F")"

  BAD="$(awk -v s="$R_B4" -v e="$E_B4" -v ids="$D1IDS" '
    BEGIN { k = split(ids, arr, "\n"); for (i=1;i<=k;i++) if (arr[i] != "") valid[arr[i]] = 1 }
    $0 ~ s { inR=1; prev=0; next }
    inR && $0 ~ e { exit }
    inR {
      if ($0 ~ /^\|/) {
        if (prev == 0) { prev=1; next }                          # 表头行
        if ($0 ~ /^\|[-: |]*\|[[:space:]]*$/) { prev=1; next }    # 分隔行
        n=split($0, a, "|")
        if (n < 7) { prev=1; next }
        pos=a[3]; gsub(/\*/, "", pos); gsub(/^[[:space:]]+|[[:space:]]+$/, "", pos)
        if (pos == "") { prev=1; next }                           # 空占位行
        d=a[6]; gsub(/\*/, "", d); gsub(/^[[:space:]]+|[[:space:]]+$/, "", d)
        if (d == "" || d == "—" || d == "-" || d == "无") { print pos "  ← 未填「对应改动点」"; prev=1; next }
        t=d; found=0; ghost=""
        while (match(t, /[0-9]+/)) {
          num=substr(t, RSTART, RLENGTH); t=substr(t, RSTART+RLENGTH); found=1
          if (!(num in valid)) ghost = ghost "#" num " "
        }
        if (!found)            print pos "  ← 「对应改动点」里没有编号"
        else if (ghost != "")  print pos "  ← 指向 D1 中不存在的改动点：" ghost
        prev=1
      } else { prev=0 }
    }' "$F")"

  if [ -z "$BAD" ]; then
    ok "B4 每一行都有对应改动点，且编号真实存在于 D1"
  else
    ng "B4 ↔ D1 闭环不成立（「改一处崩三处」最常漏在这里）："
    printf '%s\n' "$BAD" | sed 's/^/       - /'
  fi
fi
echo

# ---------------------------------------------------------------- 4 分级必填段

echo "[4] 分级必填段"

# 4.1 小节存在性 ★ —— 闭住「整段删掉仍全绿」这个洞。
#     只查小节标题在不在，不查内容填没填（内容由 4.2 与各专项检查负责）。
case "$LEVEL" in
  L1)     REQ="A1 A4 D1 D4 E4 E5" ;;
  L2|L3)  REQ="A1 A2 A3 A4 A5 A6 A7 B1 B2 B3 B4 B5 B6 C1 C2 C3 D1 D2 D3 D4 E1 E2 E3 E4 E5" ;;
  *)      REQ="" ;;
esac
# A0（客户原始需求）与 A9（人确认）自 V1.13 起进必填；存量单豁免（见上 LEGACY）。
# ⛔ 必须在下面按状态追加 F 段之前算完 —— 那段逻辑不动。
if [ -n "$REQ" ]; then
  if [ "$LEGACY" = 1 ]; then
    skip "旧模板单（模板版本「${TPL_VER:-无}」，早于 V1.13）：A0/A9 不列入必填——存量单不追改"
  else
    REQ="A0 A9 $REQ"
  fi
fi
# F 段只在终态才要求：未上线的单写「（未上线，待填）」是合法形态，不该强求 F 小节标题存在
case "$STATUS" in
  已上线|已回滚)
    case "$LEVEL" in
      L1)    REQ="$REQ F5" ;;
      L2|L3) REQ="$REQ F1 F2 F3 F4 F5" ;;
    esac ;;
esac
REQ_MISS=""
for h in $REQ; do
  grep -qE "^### ${h}[. ]|^### ${h}\$" "$F" || REQ_MISS="$REQ_MISS $h"
done
if [ -z "$REQ" ]; then
  skip "级别无法识别，跳过小节存在性校验"
elif [ -z "$REQ_MISS" ]; then
  ok "$LEVEL 必填小节齐备（$(printf '%s' "$REQ" | wc -w | tr -d ' ') 个）"
else
  ng "$LEVEL 缺少必填小节：$REQ_MISS"
fi

# 4.2 段内内容
if [ -z "$LEVEL" ]; then
  ng "变更级别无法识别（应为 L1 / L2 / L3）"
else
  ok "变更级别 = $LEVEL"
  case "$LEVEL" in
    L1)
      a4f="$(has_content "$F" "$R_A4" "$E_A4")"
      e4f="$(filled_rows "$F" "$R_E4" "$E_E4")"
      e5f="$(filled_rows "$F" "$R_E5" "$E_E5")"
      [ "$a4f" -gt 0 ] && ok "A4 验收标准已填" || ng "L1 必填段缺 A4"
      [ "$e4f" -gt 0 ] && ok "E4 回滚方案已填" || ng "L1 必填段缺 E4（回滚方案成本一句话，不能省）"
      [ "$e5f" -gt 0 ] && ok "E5 执行结果已填" || ng "L1 必填段缺 E5（执行结果）"
      skip "A1「要什么」与 F5「本次学到的」是叙述内容，机械不可判——人工确认"
      ;;
    L3)
      cf="$(filled_rows "$F" "$R_C" '^## ')"
      [ "$cf" -gt 0 ] && ok "C 段技术方案已填（L3 强制）" || ng "L3 必须有 C 段技术方案"
      ;;
  esac
fi

# 4.3 D4「下一步要做」★ —— 断点能不能接续全靠它
if [ "$STATUS" = "进行中" ]; then
  d4n="$(tv "$F" "下一步要做")"
  case "$d4n" in
    ""|"（"*|*"写具体"*) ng "状态为「进行中」但 D4「下一步要做」未填——下个会话无法接续" ;;
    *) ok "D4 下一步要做 = $d4n" ;;
  esac
else
  skip "D4「下一步要做」仅在「进行中」时校验（当前「${STATUS:-未填}」）"
fi

# 4.4 已上线必须回填实际工作量（估时准确度靠它，否则永远不知道估得准不准）
#     L1 没有 D2（无工作量表），不适用
if [ "$STATUS" = "已上线" ] && [ "$LEVEL" = "L1" ]; then
  skip "L1 无 D2，不校验工作量（估时准确度由 L2/L3 承担）"
elif [ "$STATUS" = "已上线" ]; then
  aw="$(tv "$F" "实际工作量" | sed -e 's/（.*$//' -e 's/[[:space:]]*$//')"
  case "$aw" in
    ""|*"回填"*|"0 人天"|"0"|"—") ng "状态为「已上线」但 D2「实际工作量」未回填（估时准确度靠它）" ;;
    *) ok "实际工作量 = $aw" ;;
  esac
fi
echo

# ---------------------------------------------------------------- 5 A4 归属

echo "[5] A4 每条验收标准挂在某个功能下"
if [ "$LEVEL" = "L1" ]; then
  skip "L1 无功能清单，验收标准不必挂功能"
else
  ORPHAN="$(awk -v s="$R_A4" -v e="$E_A4" '
  $0 ~ s { inR=1; next }
  inR && $0 ~ e { exit }
  inR && /^#### F/ { seen=1 }
  inR && /^\|/ {
    n=split($0, a, "|"); if (n < 3) next
    c=a[2]; gsub(/^[[:space:]]+|[[:space:]]+$/, "", c); gsub(/\*/, "", c)
    if (c ~ /^[0-9]+$/ && !seen) print c
  }' "$F")"
  if [ -z "$ORPHAN" ]; then
    ok "无游离的验收标准"
  else
    ng "以下验收标准出现在任何功能标题之前（必须挂在某个 F 下）：#$(printf '%s' "$ORPHAN" | tr '\n' ' ')"
  fi
fi
echo

# ---------------------------------------------------------------- 6 互审记录

echo
echo "[6] 互审记录（终态必须留下审查痕迹）"

# 判据是「文件存在且非空」——**不数 D5 表格第二列的非空行**：
# 那个隐式契约模板里没写、谁挪列谁静默失效。文件存在与否没有列序依赖。
# ⛔ 也不要用「未闭环」之类关键词做判据。
if [ "$STATUS" = "已上线" ] || [ "$STATUS" = "已回滚" ]; then
  if [ -s "$REC" ]; then ok "互审记录已填（${REC##*/}）"
  else ng "状态为「${STATUS}」但缺互审记录（$REC）——「审过了」没有痕迹"; fi
else
  skip "互审记录仅在终态校验（当前「${STATUS:-未填}」）"
fi
echo

# ---------------------------------------------------------------- 7 表格列数守卫

# ⛔ 本脚本大量**按列序取值**——`a[3]` 当"值列"、`a[8]` 当"批次"。
#    表格一加列 / 一删列 / 一换列，取值就**静默错位**：可能把红判成绿，而且**没有任何东西会告诉你**。
#    [6] 段的老注释也提过这件事（"谁挪列谁静默失效"）——本节把它从"绕开"改成"守住"。
# 声明每张表**应有的列数**（`awk` 按 `|` 分割后的 n，**含首尾两个空段**）：
#   7 列的表格 → n=9 · 5 列 → n=7。
# ⛔ **只守"脚本真正会读的那些行"**（按首格正则筛，与 `count_rows` 同一套判据）——
#    一个区域里可能有好几张表（A3 有"功能清单 + 交付批次"，D1 有三张），
#    整区一并守会把子表当成"列数不符"，**误报比漏报更糟**（会训练人忽略红灯）。
# ⛔ 也不守 E4 / E5——那两节允许写成散文。

echo "[7] 表格列数守卫"
guard_cols() {  # $1=file $2=startRe $3=endRe $4=首格正则 $5=期望 n $6=表名
  local bad
  bad="$(awk -v s="$2" -v e="$3" -v fr="$4" -v w="$5" '
    $0 ~ s { inR=1; prev=0; next }
    inR && $0 ~ e { exit }
    inR {
      if ($0 ~ /^\|/) {
        if (prev == 0) { prev=1; next }
        if ($0 ~ /^\|[-: |]*\|[[:space:]]*$/) next
        n=split($0, a, "|"); if (n < 3) { prev=1; next }
        cc=a[2]; gsub(/^[[:space:]]+|[[:space:]]+$/, "", cc); gsub(/\*/, "", cc)
        if (cc ~ fr && n != w) printf "第%d行 n=%d；", NR, n
        prev=1
      } else { prev=0 }
    }' "$1")"
  if [ -z "$bad" ]; then ok "$6 列数一致（n=$5）"
  else ng "$6 **列数不符**（期望 n=$5，含首尾空段）——按列序取值会静默错位：$bad"; fi
}

guard_cols "$F" "$R_A3" "$E_A3" '^F[0-9]+$' 9 "A3 功能清单"
guard_cols "$F" "$R_B4" "$E_B4" '^[0-9]+$'  7 "B4 需同步修改"
guard_cols "$F" "$R_D1" "$E_D1" '^[0-9]+$'  9 "D1 改动点清单"
echo

# ---------------------------------------------------------------- 结论

if [ "$FAIL" -eq 0 ]; then
  echo "✅ 校验通过"
  exit 0
else
  echo "❌ 校验未通过——先修红项，不要带着红项提 PR"
  exit 1
fi
