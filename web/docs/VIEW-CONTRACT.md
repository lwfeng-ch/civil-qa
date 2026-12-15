# 视图改造契约（2026-12-13 · 本轮 UI 重构）

> 这份契约是给并行改 `web/src/views/*.vue` 的执行者看的。**只有一份事实源**，改视图前先读完。
> 契约之外的东西（样式令牌、外壳、路由）已经改完，不要回改。

## 0. 硬边界（违反即回退）

1. **只允许改** `web/src/views/<你负责的文件>.vue`。
2. **禁止修改**：`web/src/styles/*.css`、`web/src/App.vue`、`web/src/main.js`、`web/src/api.js`、
   `web/src/useAsync.js`、`web/src/useTheme.js`、`web/src/components/*`、`web/index.html`、
   `web/vite.config.js`、`package.json`、任何 `app/**`、`tests/**`。
3. **禁止新增依赖**，禁止引入图标库、UI 框架、图表库、远程字体。
4. **禁止改变数据流**：不许改 `api.js` 里的方法名/参数结构；不许改接口路径；
   不许把「后端返回什么」改成「前端算一个近似值」。字段名一律照抄后端返回值。
5. **禁止改变的语义**：门控、拒答、引用核验、密钥「只写不读」等业务约束原样保留。
   文案可以更清楚，但不能把「未验证」写成「已验证」，不能删除免责声明。
6. 组件必须能**离线**跑（`CIVIL_QA_OFFLINE=1` 时后端用 fake provider）。

## 1. 可以直接用的样式件（已在 styles/ 里定义，禁止另造一套）

布局：`.app` `.main` `.page-head`（外壳已渲染，页面**不要**再写页头）
容器：`.card` `.card.tight` `.card.flush` `.card-head` `.card-sub` `.card-body` `.card-foot`
栅格：`.grid` `.grid-2` `.grid-3` `.grid-4` `.split` `.split.even` `.split.sidebar`（330px+1fr）`.split.sidebar-wide`（340px+1fr）
表单：`.input` `.select` `.textarea` `label.field` `.field-hint` `.seg` `.tabs` `.chip` `.chip-list`
按钮：`.btn` `.btn.primary` `.btn.ghost` `.btn.sm` `.btn.icon` `.btn.danger` `.btn.ok` `.btn.armed`
标签：`.tag` + `.ok/.warn/.bad/.info/.neutral/.accent`
表格：`.table` `.table-scroll` `.table-wrap` `.table.calls-table` `.num` `.mono` `.strong` `.clip` `.nowrap`
     行可点：`<tr class="rowlink">`；展开行：`<tr class="expand-cell"><td colspan="N">`
指标：`.stat` `.stat .label` `.stat .value`（可加 `.sm/.md/.xs`）`.stat .foot` `.stat.accent`
比例：`.meter` `.meter .bar-track` `.meter .val` `.meter-row` `.meter-row .meter-head` `.bar-track` `.bar-fill` `.bar-track.sm`
图表：`.spark` `.spark-col` `.spark-bar` `.spark-fail` `.spark-x` `.chart-legend`
瀑布：`.wf-row` `.wf-name` `.wf-track` `.wf-bar`（`.bad/.info/.neutral`）`.wf-ms` `.wf-io`
流程：`.pipeline` `.stage` `.s-label` `.s-value`
状态：`.empty` `.empty.sm` `.state-err` `.skeleton` `.banner`（`.bad/.info`）
其它：`.kv` `.kv.two` `.answer` `.rich` `.pre` `.divider` `.disclaimer` `.bubble` `.bubble.user`
     `.bubble.assistant` `.bubble-head` `.bubble-body` `.pager` `.timeline` `.tl-item`（`.ok/.warn/.bad`）
     工具类：`.row`（`.wrap/.end/.between`）`.col` `.spacer` `.muted` `.dim` `.small` `.xsmall`
     `.strong` `.accent-text` `.ok-text` `.warn-text` `.err-text` `.mono` `.sr-only`

**颜色只能写 `var(--token)`**：`--bg --bg-deep --panel --panel-2 --panel-3 --line --line-soft
--line-strong --text --muted --dim --accent --accent-fill --accent-hi --accent-soft --accent-line
--ok --ok-soft --ok-line --warn --warn-soft --warn-line --bad --bad-soft --bad-line --info --info-soft
--info-line --on-accent --sp-1..6 --fs-2xs..3xl --radius --radius-sm --radius-xs --radius-lg`

## 2. 必须遵守的通用做法

- **禁止再用内联 `style="..."` 写颜色/尺寸**。原来那些 `<div style="padding: 14px 16px">` 一律换成
  组件类的组合。确实需要一次性布局（如 `width: 220px` 的输入框）可以保留，但只能用 `var(--sp-*)`。
- **禁止出现十六进制颜色**（`#0f1210` 这种必须换成 token）。
- 页面首屏必须有：加载态（`.empty` 或 `.skeleton`）、错误态（`.state-err` 带原因）、空态（`.empty` 带下一步动作）。
- 表格：能点进详情的行加 `class="rowlink"`，并加 `tabindex="0" @keydown.enter="..."` 让键盘也能进。
- 图表/趋势柱：容器加 `role="img"` + `:aria-label` 文字摘要；或旁边给 `.chart-legend`。
- 分页/筛选：把「查询」放进筛选卡片右端，不要单独占一行；筛选项超过 5 个时用 `.tabs` 或 `.seg`。
- **单位统一**：耗时用 `fmtMs`，百分比用 `fmtPct`（保留一位小数），整数用 `fmtInt`，时间用 `fmtTime`。
  不再手写 `(x*100).toFixed(1)`。
- 窄屏（≤720px）：任何 `width: Npx` 的固定宽度都必须能被 `.row.wrap` 折行，或改 `flex: 1; min-width: 0`。

## 3. 已经确认可用的 composable

```js
import { useAsync } from '../useAsync'
const { data, err, loading, run } = useAsync(() => monitor.traces({ ... }), { items: [], total: 0 })
onMounted(run)
// 轮询：run({ silent: true }) —— 不闪「加载中」
```
`data` 是 `shallowRef`，**整体替换**才能触发更新；不要原地 `data.value.items.push(...)`。

## 4. 交付前自检（每个人都要跑）

```powershell
cd D:\work\毕设
$env:PYTHONIOENCODING='utf-8'; $env:PYTHONUTF8='1'
& D:/ProgramData/anaconda3/envs/civil-qa/python.exe scripts/build_web.py
```
构建必须成功，且输出里**没有** `Unknown at rule` / `Unexpected token` 之类的 CSS 错误。
构建失败时：先看你改的文件，不要改 styles/ 里的东西来「绕过」。

另外自查：
- `Select-String -Path web\src\views\<你的文件> -Pattern '#[0-9a-fA-F]{3,6}'` → 必须无输出
- `Select-String -Path web\src\views\<你的文件> -Pattern 'styles\.css'` → 必须无输出
- 在文件里搜索 `style="`，逐条确认「只用于一次性布局，且不含颜色」。

## 5. 汇报格式

每个文件一段：
`路径:行号` — 改了什么 — 为什么（对应哪类问题：复用 / 信息层级 / 状态覆盖 / 响应式 / 可访问性）
最后贴构建输出的最后三行。
