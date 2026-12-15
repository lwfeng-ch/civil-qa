# 前端设计研究笔记 · 民事法律问答 + 可观测性监控台

> 本文是**外部权威资料的实际抓取记录 + 本项目落地清单**。
> 每条外部结论都对应一个真实抓到的页面，抓不到的写「未获取」并列出尝试过的 URL。
> 与本仓库 `web/DESIGN.md`（设计定调与令牌）互补：那份写「我们定了什么」，这份写「外部依据是什么、本项目实测差在哪、怎么验收」。
>
> 抓取时间：2026-12-13。工具：`web_fetch`（`web_search` 本轮不可用，见 §0）。
> **实测基线**：本文所有「本项目数值」均按**当前工作区代码**复算（`web/src/styles/*.css` 六个分层文件、`App.vue`、`index.html`），非引用二手结论。

---

## 〇、检索方法与证据边界

| 项 | 状态 |
|---|---|
| `web_search` | **不可用**。返回 `DeepSeek API error (HTTP 402): Insufficient Balance`。故本轮**没有做关键词检索**，改为直接 `web_fetch` 已知权威 URL，来源覆盖面受我已知 URL 限制。 |
| `web_fetch` | **可用**。下方 16 个来源均为本轮真实抓取。 |
| PDF | `web_fetch` 报 `unsupported content type "application/pdf"`，Stephen Few 的 PDF 原文无法读取正文，**故本文不引用其 PDF 内容**。 |
| 深色主题权威来源 | **未获取**。Material 3 / Material 2 页面正文由 JS 渲染，`web_fetch` 只取到 `<title>`；Wayback 返回 429。因此 §四 的深色界面结论**全部标注为本项目实测推导**，不伪造外部出处。 |

### 抓取失败记录（不编造，照实记）

| 目标 | 尝试过的 URL | 结果 |
|---|---|---|
| NN/g 仪表盘设计 | `nngroup.com/articles/dashboard-design/`、`.../dashboard-design-principles/`、`.../videos/dashboard-design/` | 全部 404 |
| NN/g 仪表盘正文 | `nngroup.com/articles/dashboards-preattentive/` | HTTP 200，但正文被截断、仅剩导航与标题 → **未获取正文** |
| NN/g 文章索引 | `nngroup.com/articles/` | 200，仅站点导航 |
| Wayback 回抓 | `web.archive.org/web/2024/https://www.nngroup.com/articles/dashboards-preattentive/` | **429** Too Many Requests |
| Stephen Few 书目站 | `perceptualedge.com/library.php` | **200，可用**（见 S9） |
| Stephen Few bullet / sparkline PDF | `.../Bullet_Graph_Design_Spec.pdf`、`.../bullet_graph.pdf`、`.../bullet_graphs.pdf`、`.../best_practices_for_scaling_sparklines.pdf` | PDF 类型不支持 / 404 |
| Tableau 可视化指南站 | `tableau.github.io/data-visualization-guidelines/` | 404（站点已不存在）；改用 Tableau 帮助文档替代 |
| Amplitude 图表指南 | `amplitude.com/blog/chart-types` → 重定向 `/blog` | 落到博客首页，无选型内容 → 未获取 |
| Material 3 颜色角色 | `m3.material.io/styles/color/roles` | 200 但正文 JS 渲染，仅得 `<title>` |
| Material 2 深色主题 | `m2.material.io/design/color/dark-theme.html` | 同上 |
| MDN 自定义属性 | `developer.mozilla.org/.../Guides/Custom_properties/Using` | 404；改用 `.../Cascading_variables/Using_custom_properties` 成功 |
| Tufte 原文 | `edwardtufte.com/bboard/q-and-a-fetch-msg?msg_id=0001OR` | 重定向到站点首页；改用 `/notebook/chartjunk/` 成功 |
| DDG HTML 搜索 | `html.duckduckgo.com/html/?q=site:nngroup.com+dashboard` | 连接超时，不可用 |

---

## 一、检索清单（16 个真实抓取来源）

### S1 · Vue.js 官方文档 · Composables
- **URL**：https://vuejs.org/guide/reusability/composables.html
- **主题**：Vue 3 组件化 / 可组合函数
- **关键结论（原文要点）**：
  1. 「a "composable" is a function that leverages Vue's Composition API to encapsulate and reuse **stateful logic**」——与 lodash 式无状态工具函数明确区分。
  2. 「by convention, composable function names start with **"use"**」。
  3. 「Each component instance calling `useMouse()` will create its own copies of `x` and `y` state」——每次调用产生独立状态；共享状态应走状态管理。
  4. 副作用挂宿主生命周期：`onMounted` / `onUnmounted`，composable 内可用全套 Composition API，且可嵌套调用。
  5. 可接受 `ref` 或 **getter**（`useFetch(() => '/posts/' + props.id)`），实现用 `watchEffect()` + `toValue()`。
- **可直接用**：1/2/4 约束主观测 composable 的签名与清理；5 是「筛选变化就重取」的正确写法。

### S2 · Vue.js 官方文档 · Performance
- **URL**：https://vuejs.org/guide/best-practices/performance.html
- **主题**：大表 / 大列表性能
- **关键结论**：
  1. 分两类看：**Page Load Performance**（LCP、INP）与 **Update Performance**。
  2. Props 稳定性：「whenever `activeId` changes, **every** `<ListItem>` in the list has to update」；应在父组件算好 `:active="item.id === activeId"`。
  3. **Virtualize Large Lists**：「rendering a list with thousands of items **will** be slow due to the sheer number of DOM nodes」；点名 `vue-virtual-scroller`、`vue-virtual-scroll-grid`、`vueuc/VVirtualList`。
  4. **Reduce Reactivity Overhead**：深层响应式在「a single render needs to access 100,000+ properties」时才显著；逃逸口 `shallowRef()` / `shallowReactive()`，代价是「must now treat all nested objects as immutable」，只能替换根值。
  5. `v-once`：内容依赖运行时数据但**永不需要更新**时，整个子树跳过后续更新；`v-memo` 用于条件性跳过大型子树。
  6. Computed 稳定性（3.4+）：返回对象字面量的 computed 每次都是新对象，永远判为「变了」；需手动比较旧值并返回旧值。
  7. 「component instances are much more expensive than plain DOM nodes」——大列表里克制抽象。
- **可直接用**：2/3/6 对应 `/obs/calls` 宽表与 trace 列表；4 是「暂不引入」的判断依据。

### S3 · Vue.js 官方文档 · Accessibility
- **URL**：https://vuejs.org/guide/best-practices/accessibility.html
- **主题**：可访问性工程做法
- **关键结论**：
  1. **Skip link**：每页顶部加「跳到主内容」；默认 `opacity: 0`，`:focus` 时显示。
  2. **路由切换后焦点回页首**：`watch(() => route.path, () => backToTop.value.focus())`，配合 `<span ref="backToTop" tabindex="-1" />`。
  3. **Headings**：`h1`–`h6` 顺序嵌套、不跳级、「Use actual heading tags instead of styling text to give the visual appearance of headings」。
  4. **Landmarks**：`header`→`banner`、`nav`→`navigation`、`main`→`main`、`footer`→`contentinfo`、`aside`→`complementary`、`section`→`region`（「Label must be provided for this element」）。
  5. **Labels**：`<label for>` 与 `id` 显式配对，「Explicitly setting the labels with a matching id is better supported by assistive technology」；`aria-labelledby` 用于屏幕上有可见标签文字时。
  6. 可复用组件里生成 id 用 `useId()`，勿硬编码。
- **可直接用**：1/2/3/4 是 §四 的结构验收项；6 用于行内联动控件。

### S4 · W3C WAI · WCAG 2.2 SC 1.4.3 Contrast (Minimum)，AA
- **URL**：https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html
- **关键结论**：
  1. 正文与文字图像 ≥ **4.5:1**；**大号文字** ≥ **3:1**。
  2. 大号文字 = **18pt 常规 / 14pt 粗体**；该页注明 `1pt = 1.333px`，约 **24px / 18.5px**。
  3. 阈值**不四舍五入**：「the computed values should not be rounded (e.g., 4.499:1 would not meet the 4.5:1 threshold)」。
  4. 「it is a failure if no background color is specified when the text color is specified」——只声明前景不声明背景即失败。
  5. 「this success criterion only applies to **text**」；placeholder 文字、hover 文字、focus 时出现的文字**都要满足**；图表图形由 1.4.11 覆盖。
  6. 相对亮度 `L = 0.2126R + 0.7152G + 0.0722B`（分量 ≤0.04045 时 /12.92，否则 `((c+0.055)/1.055)^2.4`）；对比度 `(L1+0.05)/(L2+0.05)`。
- **可直接用**：3 决定验收脚本不取整；5 直接命中本项目 placeholder 用 `--dim` 的问题（见 §4.2）；6 是本文全部数字的计算依据。

### S5 · W3C WAI · WCAG 2.2 SC 1.4.11 Non-text Contrast，AA
- **URL**：https://www.w3.org/WAI/WCAG22/Understanding/non-text-contrast.html
- **关键结论**：
  1. 「Visual information required to identify **user interface components and states**」与「**Graphical Objects**」对相邻色 ≥ **3:1**。
  2. 不适用于 inactive 组件；阈值同样不取整（「2.999:1 would not meet the 3:1 threshold」）。
  3. **边界不是必须的**：控件若有可见文字/图标足以被识别，「a border … is not required」；但**焦点指示器仍需足够对比**。
  4. 状态标识若靠**纯色相**区分，易违反 1.4.1 Use of Color；靠亮度对比才稳。
  5. 细线有风险：「particularly thin lines and shapes … may be rendered … much fainter」。
- **可直接用**：1 判定本项目 checkbox 边框不达标（§4.2）；3 允许输入框边框保持装饰性 `--line`；5 支持「发丝线只做装饰」的分工。

### S6 · W3C WAI · WCAG 2.2 SC 2.5.8 Target Size (Minimum)，AA（2.2 新增）
- **URL**：https://www.w3.org/WAI/WCAG22/Understanding/target-size-minimum.html
- **关键结论**：
  1. 指针目标 ≥ **24×24 CSS px**；五项例外：Spacing / Equivalent / Inline / **User Agent Control** / Essential。
  2. **Spacing 例外可量化**：目标 <24×24 时，以包围盒中心画 **直径 24px 的圆**，只要不与其它目标（或其它欠尺寸目标的圆）相交即通过。
  3. 「conceptually possible to draw a solid 24 by 24 CSS pixel square … completely within the target」；圆角切角会导致欠尺寸。
  4. 「The requirement is independent of the zoom factor」——不能靠「用户会放大」豁免。
  5. 达标技艺：`C42: Using min-height and min-width on target container to ensure sufficient target spacing`。
  6. **Essential 例外**可适用于「an interactive data visualization where targets are necessarily dense」。
- **可直接用**：5 是 `.chip` 改造依据（加 `min-height` 扩点击区、视觉不变）；6 是图表密集柱可援引的例外，但仅限图表内、不含工具栏。

### S7 · W3C WAI · WCAG 2.2 SC 2.4.11 Focus Not Obscured (Minimum)，AA（2.2 新增）
- **URL**：https://www.w3.org/WAI/WCAG22/Understanding/focus-not-obscured-minimum.html
- **关键结论**：
  1. 组件获得键盘焦点时「is **not entirely hidden** due to author-created content」——AA 只要求「不是完全被挡」。
  2. 典型遮挡源：**sticky header / sticky footer / 非模态对话框**；cookie banner 式 sticky 内容「will fail … if it entirely obscures a component receiving focus」。
  3. 达标技艺 **C43 · CSS `scroll-padding` 让内容滚出遮挡区**；对应失败案例 **F110（sticky header/footer 完全遮住焦点元素）**。
  4. 焦点指示器若被完全遮挡，另行违反 2.4.7。
  5. 半透明遮罩下，焦点指示器仍需满足 1.4.11 对比。
- **可直接用**：本项目 `--head-h: 56px` 且有 sticky 外壳，是典型 F110 场景；当前 `scroll-padding` 命中数为 **0**（见 §4.2）。

### S8 · W3C WAI · WCAG 2.2 SC 2.4.13 Focus Appearance，**AAA**
- **URL**：https://www.w3.org/WAI/WCAG22/Understanding/focus-appearance.html
- **关键结论（注意是 AAA，非 AA）**：
  1. 焦点指示器面积 ≥ 未聚焦组件「**2 CSS pixel thick perimeter**」的面积。
  2. 且「contrast ratio of at least **3:1** between the same pixels in the **focused and unfocused states**」——这是**状态间变化量**，与 1.4.11 的「相邻颜色对比」是两把尺子。
  3. 矩形最小面积 `4h + 4w`；圆 `4πr`；圆角矩形 `4h + 4w − (16 − 4π)r`。
  4. inset（内嵌）2px 指示器**不达标**，需 ≥3px；`outline` / `border` / 外偏移 2px 达标。
  5. C40 双色技巧：只要**满足 3:1 变化的那一部分**自身达到最小面积即可。
  6. 「Prefer using focus indicator techniques that scale with both the width and height of the focused control」。
- **可直接用**：本项目 `:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px }` 按 1/2/4 判为**达标**（外偏移 2px 属达标形态）；`--focus-ring` 对底色的实测见 §4.1。

### S9 · Stephen Few / Perceptual Edge · 著作与文章索引
- **URL**：https://www.perceptualedge.com/library.php
- **关键结论（仅限该页实读文字）**：
  1. 论 *Information Dashboard Design, 2nd ed.*：仪表盘是「present critical information **at a glance**」，但「few do so effectively」；好的仪表盘「engage the power of visual perception to communicate a dense collection of information efficiently」。
  2. 同书：仪表盘的视觉技能「are not intuitive but rather **learned**」——需要显式规则。
  3. 论 *Show Me the Numbers*：「Most presentations of quantitative information are **poorly designed**—painfully so, often to the point of misinformation」。
  4. 该页列出可引用的篇目（**标题本身即结论方向**）：*Bullet Graph Design Specification*、*Best Practices for Scaling Sparklines in Dashboards*、*Save the Pies for Dessert*、*Grid Lines in Graphs are Rarely Useful*、*Practical Rules for Using Color in Charts*、*Keep Radar Graphs Below the Radar — Far Below*、*Dashboard Confusion*、*Line Graphs and Irregular Intervals—An Incompatible Partnership*、*Displaying Missing Values and Incomplete Periods in Time Series*、*Dual-Scaled Axes in Graphs*。
- **可直接用**：结论 4 的篇目支撑 §三 的选型与三条禁令。**注意：只读到标题，未读 PDF 正文，故 §三 不给「原文数字」。**

### S10 · Tableau 官方帮助 · Choose the Right Chart Type
- **URL**：https://help.tableau.com/current/pro/desktop/en-us/what_chart_example.htm
- **关键结论**：
  1. 选型三要素：「The questions you are trying to ask / The properties of your data / How you want to present and communicate your insights」。
  2. 官方九类信息与对应图形：
     - **Change over time** → 折线、斜线图、高亮表（问「How quickly has this measure changed?」）
     - **Correlation** → 散点图、高亮表
     - **Magnitude** → **条形图**、打包气泡、折线
     - **Deviation** → **bullet chart**、条形图、组合图
     - **Distribution** → 直方图、箱线图、帕累托图
     - **Ranking** → 条形图 + 排名计算 / Top N
     - **Part-to-Whole** → 饼图、面积图、堆叠条形、树图
     - **Spatial** → 填充地图、符号地图
     - **Flow** → 桑基图、路径图
  3. 「Deviation charts show how far a value varies from some baseline, such as the average or median」。
  4. 「Magnitude shows the relative size or value of two or more **discrete** items」。
- **可直接用**：§三 决策表的骨架。本项目指标恰好落进 Change over time / Part-to-Whole / Deviation / Magnitude 四类。

### S11 · Tableau 官方帮助 · Visual Best Practices
- **URL**：https://help.tableau.com/current/pro/desktop/en-us/visual_best_practices.htm
- **关键结论**：
  1. **Change color with purpose**：「use **neutral colors with a single, bright color** to highlight what you want your viewers to pay attention to」。
  2. **Limit colors**：「Too many colors can create visual overload … and impede analysis」；原文用「Years 放到 Colors 上」对比「只有两种颜色」，后者趋势线一眼可辨。
  3. 字段性质决定配色：**离散字段 → 分类调色板**（彼此可区分又能共存）；**连续字段 → 定量调色板**（单色渐变；正负值用双色发散）。
  4. **Consider your axes**：自动轴会因筛选而变、破坏跨视图比较；需要比较时「set your axes to a specific, **fixed** range」；跨度极大时才退回自动轴 + 网格线。
  5. **Tooltips**：读者会本能移动鼠标看 marks；tooltip 应「tell a mini-story」并加粗关键元素。
  6. **Format from largest to smallest**：先工作簿级、再工作表级、最后单视图元素。
- **可直接用**：1/2 与本项目「朱砂只给当前与关键动作、状态色降饱和」互为佐证；4 决定 `/obs/overview` 趋势图必须**固定 Y 轴上限**（见 §二 R-08）。

### S12 · W3C Design Tokens Community Group · Format Module 2025.10
- **URL**：https://www.designtokens.org/tr/drafts/format/（`tr.designtokens.org/format/` 跨域跳转至此）
- **关键结论**：
  1. 定位：设计令牌是「expressing design decisions in a **platform-agnostic** way」，建立组织的**共同词汇**。
  2. 文件形态 JSON；令牌 = 含 **`$value`** 的对象，「`$value` is a reserved word」；名称大小写敏感。
  3. 保留前缀：规范属性以 `$` 开头，故「token and group names **MUST NOT** begin with the `$` character」；名称中不得含 `{`、`}`、`.`（别名语法占用）。
  4. **类型继承**：`$type` 可写在组上作默认；「Tools **MUST NOT** attempt to guess the type of a token by inspecting the contents of its value」。
  5. **别名**：`{group.token}` 大括号语法；也要求支持 RFC 6901 JSON Pointer；必须检测**循环引用**并报错。
  6. **`$extends` 深合并**：「Same path = override … Different paths = merge」；覆盖是**整令牌替换**而非逐属性合并；循环非法。
  7. 可选属性：`$description`、`$extensions`（处理工具「MUST preserve any extension data they do not themselves understand」）、`$deprecated`。
  8. 状态：文档明确标注「**preview draft** … Do not attempt to implement this version」，**不是 W3C Standard**。
- **可直接用**：4/5 支撑「原始层 → 语义层 → 组件层」的分层；8 决定本项目**不引入该文件格式与工具链**，只借思想（断网答辩 + 单文件交付，加转换链是净负担）。

### S13 · MDN · Using CSS custom properties
- **URL**：https://developer.mozilla.org/en-US/docs/Web/CSS/Guides/Cascading_variables/Using_custom_properties
- **关键结论**：
  1. 自定义属性「are subject to the **cascade** and **inherit** their value from their parent」——分层靠级联与继承，不需 JS。
  2. 常见做法是定义在 `:root`；「This doesn't always have to be the case: you maybe have a good reason for **limiting the scope**」。
  3. `@property` 可声明 `syntax` / `inherits` / `initial-value`，获得类型约束。
  4. **关键限制**：「Variables do not work inside media queries and container queries」；`var()` 不能用于属性名、选择器。
  5. 属性名**大小写敏感**。
  6. 未定义/非法值会让整条声明失效，可用 `var(--x, fallback)` 兜底。
- **可直接用**：4 是硬约束——**断点不能用令牌参数化**，必须字面写在 `@media` 里（现有 `@media (max-width: 860px)` 已正确）；2 支撑「组件级覆盖用局部作用域」。

### S14 · MDN · prefers-reduced-motion
- **URL**：https://developer.mozilla.org/en-US/docs/Web/CSS/Reference/At-rules/@media/prefers-reduced-motion
- **关键结论**：
  1. 用途：探测用户是否要求「minimize the amount of **non-essential motion**」。
  2. 危害对象：「can trigger discomfort for those with **vestibular motion disorders**」；**scaling / panning 大对象**是典型触发源。
  3. 取值 `no-preference`（视为 false）与 `reduce`；`@media (prefers-reduced-motion)` 等价于 `: reduce`。
  4. 减弱规则须「with the **same specificity** but coming **later in the CSS source order**」才生效。
  5. 正确姿势是**替换成低风险动效**（示例把 `pulse` 缩放换成 `dissolve` 透明度），而非仅把时长改 0。
- **可直接用**：本项目 `.rise` 的 `translateY(10px)` 与 `.spark-bar` 的 `height` 过渡都属需降级项；现有降级块用 `!important` 正是为压过同特异性规则（结论 4）。

### S15 · MDN · prefers-color-scheme
- **URL**：https://developer.mozilla.org/en-US/docs/Web/CSS/Reference/At-rules/@media/prefers-color-scheme
- **关键结论**：
  1. 探测用户是否通过系统/UA 设置要求浅色或深色主题。
  2. 取值 `light`（未表达偏好时也按 light 处理）与 `dark`。
  3. 常见做法：「use a light color scheme by default, and then use `prefers-color-scheme: dark` to override」，也可反向。
  4. Baseline 特性，「available across browsers since January 2020」。
- **可直接用**：本项目是**显式双主题**（`[data-theme="mo"]` / `[data-theme="jian"]` + localStorage），**刻意不跟随系统**——理由是答辩现场要可预期，不能让评委的机器深色设置改变投影效果。这条要用来说明「为什么不用 `prefers-color-scheme` 自动切换」。

### S16 · web.dev · 深色模式工程实践
- **URL**：https://web.dev/articles/prefers-color-scheme
- **关键结论**：
  1. 深色模式既是审美偏好也是可访问性工具（低视力用户需要）；但**基于反色的实现**有缺陷（图片反色不可接受）。
  2. **架构**：尽量全部用 CSS 变量，让通用样式表保持中性，深浅两套只在变量层覆盖。
  3. 用 **`color-scheme`** 告诉浏览器支持哪套配色，从而让 UA 渲染对应的原生控件与滚动条。
  4. 加载策略：**不要让用户在关键渲染路径下载他用不到的那套主题 CSS**；用 `<link media>` 条件加载。
  5. AMOLED 屏幕下深色有实测省电收益（原文引 Android 案例，最高约 60%）。
  6. `Sec-CH-Prefers-Color-Scheme` 可在请求时得知偏好，避免闪烁。
- **可直接用**：2/3 与本项目现行架构**高度一致**（`tokens.css` 集中两套变量 + 各层只用 `var()` + `color-scheme: dark/light`）；6 可借鉴为「首帧不闪」的做法——本项目用 `index.html` 内联脚本读 localStorage 已达成同一目的。

---

## 二、可直接落地的规则表

「本项目现状」为本轮**实读当前代码**（`web/src/styles/{tokens,base,layout,comps,viz,index}.css`、`App.vue`、`index.html`、`views/ObsOverview.vue`）后的事实。

**两套主题实测对比度（本轮复算，脚本见 §六）**

| 前景 | 墨主题 vs `--bg` / `--panel` / `--panel-3` | 笺主题 vs `--bg` / `--panel` / `--panel-3` |
|---|---|---|
| `--text` | 15.60 / 14.83 / 13.15 | 14.53 / 15.97 / 13.30 |
| `--muted` | 7.37 / 7.01 / 6.22 | 6.76 / 7.44 / 6.19 |
| `--dim` | 4.68 / **4.45** / **3.94** | **4.17** / 4.58 / **3.82** |
| `--accent` | 6.16 / 5.86 / 5.20 | 4.59 / 5.04 / **4.20** |
| `--ok` | 7.39 / 7.02 / 6.23 | 4.83 / 5.31 / **4.42** |
| `--warn` | 8.57 / 8.15 / 7.23 | 4.69 / 5.15 / **4.29** |
| `--bad` | 6.05 / 5.75 / 5.11 | 5.61 / 6.17 / 5.14 |
| `--info` | 7.95 / 7.56 / 6.70 | 5.98 / 6.58 / 5.48 |

**加粗 = 低于 4.5:1**。结论：**墨主题只在 `--dim` 落到 `--panel` 及更浅的三个面上不达标；笺主题的 `--dim` 与四个语义色落到 `--panel-3` 时全部不达标。**

| # | 规则 | 出处 | 本项目做法 | 验收 | 现状 |
|---|---|---|---|---|---|
| R-01 | 令牌分层：原始值 → 语义 → 组件，只允许向上引用 | S12-4, S13-1 | 已建成 5 层（tokens/base/layout/comps/viz + index 汇总），`tokens.css` 头部已写明「颜色与尺寸只允许在 0 层出现字面量，其余层一律 `var(--token)`」 | `grep -nE '#[0-9a-fA-F]{3,8}\b' web/src/styles/{base,layout,comps,viz}.css` 应只剩极少数（如 `#3a3329` 残留） | ⚠️ 结构已达标；需抽查各层是否仍有硬编码色 |
| R-02 | 令牌命名禁 `$`、`{`、`}`、`.`；大小写敏感，不得只靠大小写区分 | S12-3, S13-5 | 全用 `--kebab-case`；`--fs-*`/`--sp-*`/`--radius-*` 词序统一 | `grep -nE '^\s*--.*[${}.]' web/src/styles/tokens.css` 应为空 | ✅ |
| R-03 | 令牌必须有类型归属（色/尺寸/时长/字体/层级） | S12-4 | `tokens.css` 已按「字体族/字阶/行高/间距/圆角/动效/布局尺寸/层级」分段，两套主题再按色板分段 | 新增令牌必须落在已有分段内；人工核对无错位 | ✅ |
| R-04 | **媒体查询里不能写 `var()`**，断点必须字面量 | S13-4 | 现有 `@media (max-width: 860px)` 等均为字面量 | `grep -rE '@media[^{]*var\(--' web/src/styles/` 必须为空 | ✅ |
| R-05 | 固定/多主题产品必须声明 `color-scheme`，让原生控件与滚动条跟随 | S15-2, S16-3 | 已做：`[data-theme="mo"] { color-scheme: dark }`、`[data-theme="jian"] { color-scheme: light }`，`index.html` 亦有 `<meta name="color-scheme" content="dark light">` | 打开含 `<select>` 的 `ModelSettings.vue`、含滚动条的 `/obs/calls`，控件与滚动条应随主题变色 | ✅ **已达成**（本轮初稿曾判为缺失，是重构前的旧状态） |
| R-06 | 选中/当前态不能只靠色相，需第二线索 | S5-4, S11-1 | `.tabs button.on` 用「字色 + 下边框色」双线索 ✅；`.seg button.on` 若仅换色需补 `font-weight` 或下边框 | 灰度截图（`filter: grayscale(1)`）下仍能分辨当前项 | ⚠️ `.tabs` 达标；`.seg` 需核 |
| R-07 | 状态色降饱和，强调色只给「当前 + 关键动作」 | S11-1, S11-2 | 两套主题的 `--ok/--warn/--bad/--info` 均已降饱和（笺主题进一步压深以适配纸底） | 新增颜色先问「这是第几个强调」；`DESIGN.md` §2 的 60/30/10 配比为准 | ✅ |
| R-08 | 需横向比较的图，**Y 轴上限必须固定** | S11-4 | `ObsOverview.vue:118` 仍用 `(b.traces / peak) * 100 + '%'`，`peak` 随所选范围变化 → 切 24h/7d/30d 柱高不可比。应改为**档位制上限**（如 10/50/100/500/1000 取不小于峰值的档），范围切换时上限单调不减 | 切三档时间范围截图，同一指标的柱高比例应可比 | ❌ **未实现** |
| R-09 | 吸顶元素不得完全遮住键盘焦点；用 `scroll-padding` / `scroll-margin` 兜底 | S7-1, S7-3 | `--head-h: 56px` 已令牌化但未用于 `scroll-padding`；全仓 `scroll-padding`/`scroll-margin` 命中 **0** | `html { scroll-padding-top: calc(var(--head-h) + var(--sp-2)) }`；锚点目标加 `scroll-margin-top`。验收：Tab 走完 `/obs/calls` 全表，焦点元素任何时刻不被页头完全覆盖（对照 F110） | ❌ **缺失** |
| R-10 | 焦点指示器 ≥2px 且状态间对比 ≥3:1 | S8-1, S8-2, S8-4 | 已在 `base.css:81` 全局定义 `outline: 2px solid var(--focus-ring); outline-offset: 2px`，并有 `.table tr.rowlink:focus-visible`、`.wf-row:focus-visible`、`.spark-col:focus-visible` 三处局部适配 | `--focus-ring` 对底色：墨 6.31:1、笺 4.95:1，均 ≥3:1 | ✅ **达标**（按 AAA 尺子也过） |
| R-11 | 用于**识别控件**的边框/图标/状态标记对相邻色 ≥3:1 | S5-1, S5-3 | `input[type="checkbox"]` 边框用 `--line`：墨 1.34:1、笺 1.41:1 → **改 `var(--dim)`**：墨 4.79:1、笺 4.50:1。`.select` 箭头同样检查 | 默认态与 hover 态分别取色复算 ≥3:1 | ❌ **不合规**（1.34 / 1.41） |
| R-12 | 目标 ≥24×24，或用「直径 24px 圆不相交」满足间距例外 | S6-1, S6-2, S6-5 | `.btn` 36px ✅、`.btn.sm` 28px ✅、`.btn.icon` `min-width:36px` ✅、`label.row` 34px ✅、`input[type=checkbox]` 15×15 但有 `label.row` 包裹可点 ✅；**`.chip`**（`fs-xs` + `padding:3px 9px` ≈ 21px）❌；`.tag`（约 15px）为**只读标签、不可点击**，不适用 | `.chip` 加 `min-height: 24px; display: inline-flex; align-items: center`，视觉高度不变只扩可点区。DevTools 量盒高 ≥24 | ⚠️ 仅 `.chip` 不达标 |
| R-13 | 图表内密集目标可援引 2.5.8 **Essential**，但必须给等价非图形通路 | S6-6 | `.spark-col` 柱宽通常 <24px，援引例外合理；但等价通路目前只有 `:title`（鼠标悬停才出现），**键盘不可达、读屏读不到** | 提供可折叠的 `<table>` 视图书表数据；`viz.css:7` 的注释已写明「图必须有文字等价物：`<table class="sr-only">` 或 title」——**注释已定规矩，代码未兑现** | ❌ 未兑现 |
| R-14 | 图表信息必须有非视觉等价物 | S3-1, S4-5, S5-1 | `.spark` 容器**无** `role="img"`、**无** `aria-label`；`.spark-col` 无 `tabindex`、无 `aria-label`。而 `base.css:90` 已备好 `.sr-only` 工具类却未用于图表 | 容器 `role="img" aria-label="近 24 小时请求量，峰值 X，失败 Y"`；柱体 `tabindex="0"` + `aria-label`；另给 `<table class="sr-only">`。用 NVDA 走一遍 `/obs/overview`，每张图应读出名称与关键值 | ❌ **缺失** |
| R-15 | 减弱动效：替换为低风险动效，规则需靠后或加 `!important` | S14-4, S14-5 | 已在 `base.css:122` 全局降级（`animation-duration: .001ms !important` 等），并对 `.rise, .main > *` 直接 `animation: none`；另 `scroll-behavior: auto !important` | 系统开「减少动画」后刷新，页面无位移、无高度动画 | ✅ 基本达标（可再改为 opacity 淡入以保留「有内容进来」的反馈） |
| R-16 | 大列表必须虚拟化或分页 | S2-3 | `/obs/traces`、`/obs/calls` 为分页（有 `.pager`） | 任一列表页 `document.querySelectorAll('tbody tr').length` ≤ 单页条数 | ✅ |
| R-17 | 列表项 props 要稳定，避免「改一个 id 全列表重渲染」 | S2-2 | 表格行高亮应传 `:active="row.id === activeId"` 而非把 `activeId` 传进每行 | Vue DevTools 更新高亮：切换选中行只新旧两行闪 | ⚠️ 需逐视图核对 |
| R-18 | 深层响应式仅在超大不可变结构上用 `shallowRef`，且必须整体替换 | S2-4 | 当前数据量（小时级分桶、分页列表）远未到「单次渲染访问 10 万+ 属性」的门槛 | **暂不引入**，记为观察项；若引入必须同步改「只替换根值」的写入方式 | ✅ 明确不引入（避免早优化） |
| R-19 | 页面必须有 skip link，路由切换后焦点回页首 | S3-1, S3-2 | 已做：`App.vue:109` `<a class="skip-link" href="#main-content">跳到主内容</a>`，`App.vue:143` `<main id="main-content" class="main" tabindex="-1">`，`.skip-link` 样式在 `base.css:101`（`top:-100px` → `:focus` 时 `top:12px`） | 进页面按一次 Tab 应出现「跳到主内容」；点导航切页后焦点落在 `#main-content` | ✅ **已达成** |
| R-20 | 标题层级不跳级，用真实 `<h*>` 而非样式伪装 | S3-3 | 需逐页核对 `h1→h2→h3` 连续；装饰性 `.seal` 不得用标题标签 | 无障碍树或 `document.querySelectorAll('h1,h2,h3,h4,h5,h6')` 检查层级单调 | ⚠️ 需核对 |
| R-21 | 表单控件必须有显式 `<label for>` 配对；组件内 id 用 `useId()` | S3-5, S3-6 | 需逐项核对 `ModelSettings.vue` 等表单的 `label` 是否 `for` 到对应 `id`；重复组件用 `useId()` | DevTools Accessibility 面板看每个 input 的 accessible name 非空 | ⚠️ 需核对 |
| R-22 | 对比度阈值**不取整**，正文与大字号分档 | S4-1, S4-2, S4-3 | 验收脚本保留两位小数直接比，不做 `Math.round` 后再比（`4.499` 判失败）；大字号（18pt≈24px / 14pt 粗≈18.5px）才可用 3:1 | 见 §六 脚本 | 脚本已按此实现 |
| R-23 | 禁止「只写前景不写背景」 | S4-4 | `tokens.css` 已保证所有颜色成对出现在两套主题里；若出现内联 `style="color: ..."` 需补背景 | `grep -nE 'style="[^"]*color' web/src/**/*.vue` 逐条核对 | ⚠️ 需核（`ObsOverview` 有内联 `background`，属同元素内配对，可接受） |
| R-24 | 同一语义名在**两套主题**都必须独立验证对比度，不能只验一套 | S16-2 + S4-1 | 本轮实测发现：笺主题的 `--dim` 对 `--bg` 仅 **4.17:1**，`--ok/--warn` 对 `--panel-3` 分别 **4.42/4.29**，`--accent` 对 `--panel-3` **4.20**——**均低于 4.5** | 每套主题跑一遍 §六 脚本，任一组合 <4.5 即失败 | ❌ **笺主题有 4 处不达标**（详见 §4.2） |
| R-25 | 语义色**只能用于图标/描边/标签底**，不得直接做正文色；若必须做正文，需另立深/浅一档专门文字色 | S4-1, S5-1 | 墨主题语义色全部 ≥5.11（安全），笺主题却在 `--panel-3` 上掉到 4.2–4.4。做法：笺主题新增 `--ok-text` / `--warn-text` 等比 `--ok` 更深一档，专供正文 | 正文用 `--*-text`，图标/描边继续用 `--*`；两套主题各自 ≥4.5 | ❌ 需新增 |

---

## 三、指标可视化选型决策表

分类骨架取自 S10（Tableau 官方九类信息），配色与轴处理取自 S11，禁令取自 S9 的篇目标题方向（**仅标题层面，未读 PDF 正文**）。

| 指标类型（本项目实例） | 该回答的问题 | 推荐图表 | 理由（出处） | 反例 |
|---|---|---|---|---|
| **随时间变化的请求量 / 失败数**（`/obs/overview` 趋势柱） | 「最近的量级与波动？何时开始变差？」 | **柱状（分桶）+ 失败段堆叠**；桶数 ≤ 30 | S10：Change over time；但分桶计数是离散区间量值，柱状比折线更诚实（不暗示桶内连续） | 用平滑折线画「每小时请求数」；**不等间隔时间轴用折线**（S9 篇目 *Line Graphs and Irregular Intervals—An Incompatible Partnership*） |
| **延迟分位数 p50/p95/p99 随时间** | 「尾部延迟有没有恶化？」 | **折线（三条同轴，共用同一 Y 轴上限）** | S10：Change over time → 折线；S11-4：跨范围比较必须固定轴 | 三条线各用自动轴（制造假交叉）；三线面积图互遮 |
| **耗时 vs 预算 / SLA**（单次调用是否达标） | 「离预算还有多少余量？」 | **bullet chart**：刻度带 + 实测条 + 竖线目标 | S10：Deviation「how far a value varies from some baseline」点名 bullet chart | 普通进度条（0 起点，丢掉了「预算」这个参照）；仪表盘/环形表（S9 篇目 *Dashboard Confusion* 直指隐喻过度） |
| **状态占比**（成功 / 门控降级 / 拒答 / 失败） | 「四类各占多少？比例是否失衡？」 | **100% 堆叠条**（单行横向） | S10：Part-to-Whole；4 类且需跨时间对比，堆叠条最省纵向空间 | 饼图（S9 篇目 *Save the Pies for Dessert*；4 类以上角度难判）；3D 饼图；环形图+中心大数字 |
| **维度排名**（Top N 失败门控 / Top N 慢端点） | 「最差的是哪几个？」 | **横向条形，按值降序，长度编码** | S10：Ranking → 条形 + 排名；Magnitude「Which … has the highest measure?」 | 无序条形；用颜色深浅代替长度（双重编码且不可读）；雷达图（S9：*Keep Radar Graphs Below the Radar — Far Below*） |
| **单元格内小趋势**（表格每行端点的近 N 次耗时） | 「这一行自己在变好还是变差？」 | **sparkline（无轴、无网格、单色）** | S9 篇目 *Best Practices for Scaling Sparklines in Dashboards*（仅标题层面支持「sparkline 需专门缩放约定」） | 单元格里塞完整折线（带轴带图例）；sparkline 各自独立缩放却不标注（同列不可比） |
| **分布**（单次调用耗时直方图） | 「长尾有多长？」 | **直方图（等宽分箱）** | S10：Distribution → 直方图/箱线图 | 折线连直方图顶点（暗示连续函数）；给非统计背景听众用箱线图（可读性差） |
| **单值 KPI**（今日请求数 / 失败率 / 平均耗时） | 「现在是多少？」 | **数字 + 单位 + 对比基线**，不配图 | S10：Magnitude 的极端压缩形态；S11-5：把解释写进文字而非图形 | 为单个数字配装饰性圆环/仪表；四张一模一样的圆角统计卡（本项目已用「细线分隔的账本」规避） |
| **相关性**（耗时 vs 输入 token 数） | 「长回答是不是更慢？」 | **散点图 + 趋势线** | S10：Correlation → 散点图 | 按 token 排序连折线（伪因果）；只给相关系数不给图 |
| **两条时间序列对比**（本周 vs 上周） | 「这周比上周差在哪？」 | **同图两条折线**（实/虚线区分，不只靠颜色） | S10：Change over time；S11-2：颜色要少 | 两张并排小图各自缩放（比例不同却看着相似）；**双 Y 轴**（S9 篇目 *Dual-Scaled Axes in Graphs*） |
| **缺失数据 / 采集中断** | 「这段空白是 0 还是没数据？」 | **显式断线 + 灰底区间标注**，绝不补 0 | S9 篇目 *Displaying Missing Values and Incomplete Periods in Time Series* | 把缺失桶当 0 画（制造「服务挂了又好了」的假象）；折线直接跨过空洞 |
| **门控触发原因构成** | 「降级主要是哪一类？」 | **横向条形（计数）+ 百分比标注** | S10：Magnitude / Ranking | 词云（面积不可比）；桑基图（本项目无真正的流量转移语义） |

### 三条硬禁令

1. **不用双 Y 轴**。量纲不同就拆图；同图必须同量纲。
2. **不用饼图表达 4 类以上占比**，不用任何 3D / 阴影 / 渐变填充的图元承载数值。
3. **不用雷达图**。本项目没有「多维能力画像」类指标，雷达图只会制造不可比的面积。

---

## 四、可访问性验收清单（WCAG 2.2 AA 逐条 + 本项目具体数值）

所有数值来自本轮按 WCAG 公式对**当前代码**的复算（脚本见 §六），保留两位小数，**不取整后再比**。

### 4.1 已达成（保留，勿回退）

| 条款 | 要求 | 本项目数值 | 判定 |
|---|---|---|---|
| **1.4.3** 正文对比 | ≥ 4.5:1 | 墨：`--text`/`--bg` = **15.60**、/`--panel` **14.83**；笺：/`--bg` **14.53**、/`--panel` **15.97** | ✅ |
| **1.4.3** 次级文字 | ≥ 4.5:1 | 墨 `--muted`/`--bg` **7.37**、/`--panel` **7.01**；笺 **6.76** / **7.44** | ✅ |
| **1.4.3** 强调文字 | ≥ 4.5:1 | 墨 `--accent`/`--bg` **6.16**；笺 **4.59**（对 `--bg`）；对 `--panel-3` 仅 **4.20** ❌ 见 4.2 | ⚠️ 墨达标 / 笺部分 |
| **1.4.3** 实心按钮文字 | ≥ 4.5:1 | 墨 `--on-accent`/`--accent-fill` = **4.927**；笺 = **4.986** | ✅ 余量小，改 `--accent-fill` 必须复算 |
| **2.4.13** 焦点外观（AAA 参考） | 2px 周长 + 状态间 3:1 | `outline: 2px solid var(--focus-ring)` + `outline-offset: 2px`；`--focus-ring`/`--bg-deep`：墨 **6.31**、笺 **4.95** | ✅ 按 AAA 尺子也过 |
| **2.4.1** 跳过重复区块 | 需 skip link | `App.vue:109` + `#main-content` + `base.css:101` 已完整实现 | ✅ |
| **3.0** 原生控件随主题 | 需 `color-scheme` | 两套主题各自声明 `color-scheme: dark` / `light`，`index.html` `<meta name="color-scheme" content="dark light">` | ✅ |
| **2.3.3 / 2.2.2** 动效可降级 | 尊重 reduce | `base.css:122` 全局降级块 | ✅ |
| **1.4.11** 焦点指示器对比 | ≥3:1 | 同 2.4.13 数值 | ✅ |
| **1.3.1** 语言 | `lang` 正确 | `index.html:2` `lang="zh-CN"` | ✅ |

### 4.2 不合规 / 缺失（本次必须修）

| 条款 | 要求 | 本项目实测 | 缺口 | 修法 |
|---|---|---|---|---|
| **1.4.3** | 正文 ≥4.5 | 墨 `--dim` 对 `--panel` **4.4459**、对 `--panel-2` **4.2892**、对 `--panel-3` **3.9440**；笺 `--dim` 对 `--bg` **4.1679**、`--panel-2` **4.2460**、`--panel-3` **3.8165** | `--dim` 被用作 placeholder（`comps.css:124` `.input::placeholder { color: var(--dim) }`），而 placeholder 属 1.4.3 明文覆盖范围 | ①placeholder 改用 `--muted`（墨 7.01/笺 7.44，安全）；②若 `--dim` 仍需作正文，另立 `--dim-text` 并压深 |
| **1.4.3** | 正文 ≥4.5 | 笺主题 `--ok` 对 `--panel-3` **4.42**、`--warn` **4.29**、`--accent` **4.20** | 语义色在浅色主题最深的面上不够 | 按 R-25：新增 `--ok-text`/`--warn-text`/`--accent-text` 专门给正文，比现值再深一档 |
| **1.4.11** | 识别控件 ≥3:1 | `input[type="checkbox"]` 边框 `--line`：墨 **1.3448**、笺 **1.4105**；hover `--line-strong`：墨 **1.6154**、笺 **1.7657** | 差 ~1.6–1.7 | 边框改 `var(--dim)`：墨 **4.7860**、笺 **4.5032**；hover 再深一档 |
| **2.5.8** | 目标 ≥24×24 | `.chip` = `--fs-xs`(11.5px) + `padding:3px 9px` ≈ **21px 高** | 差 3px | `.chip { min-height: 24px; display: inline-flex; align-items: center; }`，视觉不变只扩可点区（S6 技艺 C42） |
| **2.4.11** | 焦点不得被完全遮挡 | `scroll-padding`/`scroll-margin` 全仓命中 **0**；`--head-h: 56px` 已令牌化却未用于此 | 缺失 | `html { scroll-padding-top: calc(var(--head-h) + var(--sp-2)) }`；锚点/跳转目标加 `scroll-margin-top`（S7 技艺 C43） |
| **1.1.1 / 1.3.1** | 图形需文本替代 | `.spark` 无 `role`/`aria-label`；`.spark-col` 仅 `:title`，键盘不可达 | 缺失 | 容器 `role="img"` + `aria-label`；柱体 `tabindex="0"` + `aria-label`；补 `<table class="sr-only">`（`viz.css:7` 注释已定此规矩） |
| **1.4.4** | 200% 缩放不失内容 | 全站字号为 `px` 字面量（`--fs-*`），用户改**浏览器默认字号**时无效 | 浏览器缩放可用，但用户根字号设置无效 | 可选改进：`--fs-base` 等改 `rem`，或至少在 `<html>` 声明 `font-size: 100%` 后按需换算 |
| **2.4.6 / 1.3.1** | 标题层级、标签配对 | 仅抽读了 `ObsOverview.vue` 与样式层，**未逐页核对 16 个 `views/*.vue`** | 未验证 | 逐页跑 R-20 / R-21 的检查（见 §七 未完成项） |

### 4.3 本项目自定的量化门线（可直接进 CI）

1. **文字对比度**：`--text` / `--muted` / `--accent` / 四个语义色 / `--dim`，对其**可能落到的所有底色**（`--bg`、`--bg-deep`、`--panel`、`--panel-2`、`--panel-3`）逐一复算，**两套主题各跑一遍**，最小比值 ≥ **4.5**（大字号 ≥ 3.0）。
   - 当前失败项：墨 `--dim`×3 处；笺 `--dim`×3 处、`--ok`/`--warn`/`--accent`×各 1 处。**共 10 组不达标**。
2. **非文本对比度**：所有可交互控件的边框/图标/状态标记对相邻色 ≥ **3.0**。装饰性分隔线（`--line`，墨 1.25 / 笺 1.44）明确豁免，但需在注释里声明「装饰用途，不承载信息」。
3. **目标尺寸**：所有可点元素盒高与盒宽 ≥ **24 CSS px**；例外仅限图表内密集数据点（援引 2.5.8 Essential），且必须有表格等价通路。
4. **焦点**：键盘 Tab 遍历任一页面全流程，焦点环始终可见（≥2px、≥3:1），且焦点元素任何时刻不被完全遮挡。
5. **动效**：`prefers-reduced-motion: reduce` 下无位移、无缩放、无高度动画。
6. **不取整**：比较时保留两位小数直比（S4-3）。

### 4.4 与 `web/DESIGN.md` 记载的差异（口径留痕，不覆盖旧值）

`DESIGN.md` §2 记：「正文 `--text` ≈ 14:1；`--muted` ≈ 6.5:1；`--dim` ≈ 4.6:1；朱砂文字 `--accent` ≈ 5.9:1；表头 `#9c9182` ≈ 5.2:1。均达 WCAG AA。」

本轮复算（墨主题，对 `--bg`）：`--text` **15.60**、`--muted` **7.37**、`--dim` **4.68**、`--accent` **6.16**——**方向一致，数值偏保守**（旧记录更保守，不算错）。差异在于：

- 旧记录**未区分底色**。`--dim` 对 `--bg` 4.68 成立，但对 `--panel-3` 只有 **3.94**——这是新发现的口径缺口。
- 旧记录写「均达 WCAG AA」，**在 `--dim` 落到浅面、以及笺主题整体上不成立**。建议改为「按底色分别验证，见 DESIGN-RESEARCH §四」。
- 表头 `#9c9182` 在当前 `tokens.css` 中**已不存在**（现用 `--table-head-bg` + `--muted` 一系），故该项**未复算**，记为待核。

---

## 五、代码级实现要点

### 5.1 CSS 分层（现行结构已符合 S12/S13/S16，此处只补缺口）

当前 `web/src/styles/` 已是 0–4 层 + 汇总：

```text
index.css   ← 只做 @import 汇总
tokens.css  ← 第 0 层：只有令牌，无选择器（除 :root / [data-theme]）
base.css    ← 第 1 层：元素默认样式、字体、焦点、滚动条、氛围层、动效降级
layout.css  ← 第 2 层：外壳骨架 / 侧栏 / 页头 / 断点
comps.css   ← 第 3 层：卡片 / 按钮 / 表单 / 表格 / 标签 / 抽屉
viz.css     ← 第 4 层：指标账本 / 趋势柱 / 瀑布 / 明细条
```

这套结构**已经**实现了 S13-1「级联 + 继承即分层」与 S16-2「通用样式表保持中性、主题只在变量层覆盖」。相比初稿建议的三层（`--raw-*` → `--c-*` → 组件局部），现行做法用**文件分层 + 双主题同语义名**达到同等目的，且不引入新令牌名，迁移成本更低——**保留现状，不重构**。

需要补的三点：

1. **断点不可令牌化**（S13-4）：`@media (max-width: 860px)` 这类字面量必须保持，禁止 `@media (max-width: var(--bp))`（静默失效，页面无报错）。
2. **`@property` 暂不用**（S13-3）：项目要断网答辩，目标浏览器版本不确定，`@property` 兼容性风险大于收益。
3. **组件局部变量不进 `:root`**（S13-2）：如某个视图要微调柱色，在该视图根节点上声明 `--chart-bar: var(--accent)`，不要新增全局令牌。

### 5.2 composable 签名（对应 S1 / S2）

S1-2「use 前缀」、S1-4「副作用挂宿主生命周期」、S1-5「可传 ref 或 getter」、S2-4「大对象用 shallowRef 并整体替换」：

```js
// web/src/composables/useObservability.js
import { ref, shallowRef, watch, toValue, onUnmounted } from 'vue'

/**
 * @param {import('vue').MaybeRefOrGetter<{from:string,to:string,range:string}>} query
 *   接受 ref 或 getter —— 调用方传 () => props.range 即可随筛选变化重取（S1-5）
 * @returns {{ data: import('vue').ShallowRef<any>, loading: import('vue').Ref<boolean>,
 *             error: import('vue').Ref<Error|null>, refresh: () => Promise<void> }}
 */
export function useObservability(query) {
  const data = shallowRef(null)   // S2-4：大对象整体替换，避免深层代理开销
  const loading = ref(false)
  const error = ref(null)
  let ctrl = null                 // 取消上一次请求，避免竞态覆盖

  async function refresh() {
    ctrl?.abort()
    ctrl = new AbortController()
    loading.value = true
    error.value = null
    try {
      const q = toValue(query)
      const res = await fetch(`/api/obs/overview?${new URLSearchParams(q)}`, { signal: ctrl.signal })
      if (!res.ok) throw new Error(`${res.status} ${res.statusText}`)
      data.value = await res.json()   // 整体替换，符合 shallowRef 约定
    } catch (e) {
      if (e.name !== 'AbortError') error.value = e
    } finally {
      loading.value = false
    }
  }

  watch(() => toValue(query), refresh, { immediate: true, deep: false })
  onUnmounted(() => ctrl?.abort())   // S1-4：清理必须挂宿主生命周期

  return { data, loading, error, refresh }
}
```

Review checklist：

- 一律 `use` 前缀（S1-2）。
- **只暴露 `ref` / `computed` / 普通函数**，不暴露裸对象（否则丢响应性）。
- 所有监听、定时器、`AbortController` 必须在 `onUnmounted` 释放（S1-4）。
- 参数用 `MaybeRefOrGetter` + `toValue()`，不要只接受静态值（S1-5）。
- 不在 composable 内做全局单例状态，除非明确是 store（S1-3）。

> 注：仓库已有 `web/src/useAsync.js`（未改动范围的既有文件），若其签名已覆盖上述语义，应优先复用它而不是新增 `useObservability`——本段给的是**约束清单**，不是强制新建文件。

### 5.3 图表渲染方式的取舍

现状（实读 `viz.css` + `ObsOverview.vue`）：趋势图用 **DOM 柱**（`div` + `height: %`），不是 SVG/Canvas。

| 方案 | 适用规模 | 优点 | 代价 | 本项目建议 |
|---|---|---|---|---|
| **DOM（div）** | ≤ 约 60–100 图元 | 天然可聚焦、可 `aria-label`、直接吃 CSS 变量、`:hover` 与 `:focus-visible` 免费 | 图元多则慢；难画精确路径/面积 | **保留**。当前每屏桶数 ≤ 30，DOM 是最省事且最可访问的选择 |
| **内联 SVG** | 数百–数千图元 | 路径表达力强，sparkline/折线首选；可用 `<title>` + `role="img"` | 需手动管可访问性与焦点；文字排版弱于 HTML | 需要**真折线**（p50/p95/p99）或 sparkline 时改用；每个 `<svg>` 加 `role="img"` + `<title>`，关键点 `tabindex="0"` |
| **Canvas / WebGL** | 万级以上 | 性能最好 | **无 DOM 即无从附着 `aria-label`**，必须另建表格等价物；DPR、文字渲染全自己做 | **不引入**。数据量级（单机、小时级分桶）远未到需要 Canvas，引入只换来可访问性债务 |

**结论**：优先 DOM，其次内联 SVG，Canvas 不进选型。超过 200 图元时，先改成分桶更粗的聚合视图，而不是升级渲染技术。表格类大列表靠**分页**（现状）即可，不手写虚拟滚动。

### 5.4 三个会踩坑的细节

1. **`var()` 不能进媒体查询**（S13-4）——静默失效，无报错，最难排查。
2. **`prefers-reduced-motion` 规则必须靠后或加 `!important`**（S14-4）——现有 `!important` 不是图省事，是为了压过同特异性的入场动画规则，别在不理解时删掉。
3. **两套主题的对比度要分别验**（R-24）——本轮最大的发现就是「墨主题全绿不代表笺主题全绿」，笺主题有 10 组不达标。

---

## 六、复算脚本（可重跑）

保存为 `tools/contrast.mjs`，`node tools/contrast.mjs` 可复现 §四 全部数字。本轮数字由等价 PowerShell 脚本算出，逻辑一致。

```js
// 用法：node tools/contrast.mjs
const lin = c => (c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4));
const lum = hex => {
  const h = hex.replace('#', '');
  const [r, g, b] = [0, 2, 4].map(i => lin(parseInt(h.slice(i, i + 2), 16) / 255));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
// 阈值不取整后再比较（WCAG 明确 4.499 不算 4.5，见 S4-3）
const ratio = (a, b) => {
  const [x, y] = [lum(a), lum(b)].sort((m, n) => n - m);
  return (x + 0.05) / (y + 0.05);
};

const THEMES = {
  mo: {   // 墨：暖墨底 + 纸白字
    bg: '#0c0b0a', deep: '#080706', panel: '#14120f', p2: '#191611', p3: '#221e17',
    line: '#2c261e', lineStrong: '#3a3329',
    text: '#ece4d8', muted: '#a89d8d', dim: '#857a6b',
    accent: '#e07048', accentFill: '#cf5f3c', onAccent: '#170b06',
    ok: '#7aa98d', warn: '#cfa552', bad: '#d1756a', info: '#86a8cc', focus: '#e07048',
  },
  jian: { // 笺：宣纸底 + 墨字
    bg: '#f4efe6', deep: '#fbf8f2', panel: '#fdfaf4', p2: '#f7f1e6', p3: '#ede5d7',
    line: '#ddd2bf', lineStrong: '#c9bca5',
    text: '#241d16', muted: '#5c5142', dim: '#7d715f',
    accent: '#b8482a', accentFill: '#b8482a', onAccent: '#fff8f0',
    ok: '#3f7355', warn: '#8a6412', bad: '#a63a30', info: '#2f5d8c', focus: '#b8482a',
  },
};

let fails = 0;
for (const [name, t] of Object.entries(THEMES)) {
  console.log(`\n=== ${name} ===`);
  const surfaces = ['bg', 'deep', 'panel', 'p2', 'p3'];
  for (const fg of ['text', 'muted', 'dim', 'accent', 'ok', 'warn', 'bad', 'info']) {
    const cells = surfaces.map(s => {
      const r = ratio(t[fg], t[s]);
      const bad = r < 4.5 ? ' !!' : '';
      if (r < 4.5) fails++;
      return `${s}=${r.toFixed(2)}${bad}`;
    });
    console.log(fg.padEnd(7), cells.join('  '));
  }
  // 控件边框：1.4.11 要求 ≥3:1
  for (const [label, fg] of [['line', t.line], ['lineStrong', t.lineStrong]]) {
    const r = ratio(fg, t.deep);
    const bad = r < 3 ? ' !!' : '';
    if (r < 3) fails++;
    console.log(`${label.padEnd(11)}/deep = ${r.toFixed(4)}${bad}  (控件边框需 ≥3:1)`);
  }
  console.log('focus/bg =', ratio(t.focus, t.bg).toFixed(2));
  console.log('onAccent/accentFill =', ratio(t.onAccent, t.accentFill).toFixed(4));
}
console.log(`\n合计不达标组数：${fails}`);
process.exit(fails > 0 ? 1 : 0);
```

**判定规则**：正文 <4.5 → 退出码 1；控件边框 <3.0 → 退出码 1；装饰线不参与判定。这样能直接挂提交前检查，而不是靠人眼看。

---

## 七、结论摘要与未完成项

### 7.1 现行代码已做对的（勿回退）

1. **`color-scheme` 双主题声明**（R-05）：`tokens.css` 两处 + `index.html` meta，原生控件与滚动条跟随主题。
2. **skip link 全链路**（R-19）：`App.vue` 的 `<a href="#main-content">` + `<main tabindex="-1">` + `base.css` 的 `.skip-link`。
3. **焦点指示器**（R-10）：全局 `2px + offset 2px`，实测墨 6.31:1 / 笺 4.95:1，按 AAA 尺子也过。
4. **动效降级**（R-15）：`base.css` 全局 reduce 块，含 `scroll-behavior: auto`。
5. **CSS 分层**（R-01/R-03）：0–4 层文件结构 + 「字面量只允许在 0 层」的注释约定，与 S12/S13/S16 的做法一致。

### 7.2 必须修的（按优先级）

| 优先级 | 问题 | 位置 | 依据 |
|---|---|---|---|
| P1 | **笺主题 10 组对比度不达标**（`--dim`×3、`--ok`/`--warn`/`--accent` 各 1、控件边框×2 计入门线） | `tokens.css:136-190` | R-24, S4-1 |
| P1 | **checkbox 边框 1.33/1.41:1**，远低于控件 3:1 | `comps.css:140` | R-11, S5-1 |
| P1 | **placeholder 用 `--dim`**，墨主题在 `--panel` 上 4.45、笺 4.17，均 <4.5 | `comps.css:124` | R-24, S4-5 |
| P2 | **图表无 `role="img"` / `aria-label`，柱体不可聚焦**，读屏与键盘完全拿不到观测数据 | `ObsOverview.vue:116-121` | R-13/R-14, S3-1 |
| P2 | **`.chip` 21px 高**，不满足 24px | `comps.css:442` | R-12, S6-1 |
| P2 | **无 `scroll-padding`**，sticky 页头可能遮住焦点 | 全仓 0 命中 | R-09, S7-3 |
| P3 | **趋势图 Y 轴随范围缩放**，跨档不可比 | `ObsOverview.vue:118` | R-08, S11-4 |
| P3 | 字号用 `px`，用户改默认字号无效 | `tokens.css:25-33` | S4-2 |

### 7.3 未完成 / 需后续补

| 项 | 原因 |
|---|---|
| 深色主题「层级与对比度」权威一手来源 | Material 3 / 2 正文 JS 渲染，`web_fetch` 只得标题；Wayback 429。§四 的深色结论全部标为本项目实测推导 |
| Stephen Few bullet graph / sparkline 规范数值 | `web_fetch` 不支持 `application/pdf`，四个候选 URL 均不可读 |
| NN/g 仪表盘文章正文 | 三轮 URL 尝试均 404；命中页正文被截断 |
| Amplitude 图表指南 | 原 URL 重定向到博客首页 |
| Tableau 官方 visualization-guidelines 站 | 404，站点已迁移；改用 Tableau 帮助文档（S10/S11）替代 |
| WCAG 2.2 其余条款（1.4.12 文本间距、2.4.12、3.3.x、2.5.7 拖拽） | 本轮未抓取，清单未覆盖，**不应视为已验收** |
| 逐页核对 R-17 / R-20 / R-21 | 只抽读了 `ObsOverview.vue` 与样式层，未逐个读 16 个 `views/*.vue` |
| 浅色（笺）主题的实际截图验证 | 本轮只做数值复算，未在浏览器中切到 `data-theme="jian"` 逐页目视 |

> **本轮只写入本文件**，未修改 `web/src/` 下任何文件、未运行 `npm`、未改动项目配置。文中「修法」均为建议，需在正式改动时按仓库纪律（先读后改、令牌化、验收有据）执行。
>
> **状态说明**：本文初稿（16:14）基于当时的单文件 `web/src/styles.css`；写作期间另一会话已将其重构为六文件分层 + 双主题。本稿（第二版）已按重构后的代码重新逐条核对并复算全部数值，凡初稿中已因重构而失效的判断（如「缺 `color-scheme`」「缺 skip link」）均已更正为「已达成」。
