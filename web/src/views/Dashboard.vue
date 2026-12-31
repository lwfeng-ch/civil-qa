<script setup>
import { onMounted, ref, computed } from 'vue'
import { useAuth } from '../useAuth'
import { api, statusMeta, fmtPct, fmtInt, fmtMs, monitor } from '../api'

const auth = useAuth()
const showAllParts = ref(false)
const canReadTraces = computed(() => auth.has('admin.traces'))
const canMonitor = computed(() => auth.has('monitor.read'))
const shortcuts = computed(() => [
  { to: '/admin/bench', label: '单次作答', desc: '提问并核对引用', perm: 'admin.bench', icon: 'M5 4h14q2 0 2 2v9q0 2-2 2H9l-6 4V6q0-2 2-2ZM8 9h8M8 13h5' },
  { to: '/admin/corpus', label: '法条浏览', desc: '按条号或原文查找', perm: 'admin.corpus', icon: 'M3 5q5-2 9 1 4-3 9-1v14q-5-2-9 1-4-3-9-1z M12 6v14' },
  { to: '/admin/feedback', label: '反馈审阅', desc: '查看意见与复测结果', perm: 'admin.feedback', icon: 'M6 3h12q2 0 2 2v14q0 2-2 2H6q-2 0-2-2V5q0-2 2-2ZM8 8h8m-8 6 2 2 5-5' },
  { to: '/admin/eval', label: '质量评测', desc: '运行题库并对比报告', perm: 'admin.eval', icon: 'M4 20h16 M6 15v-4 M12 15V4 M18 15V8' }
].filter(link => auth.has(link.perm)))

const stats = ref(null)
const sessions = ref([])
const quality = ref(null)
const cost = ref(null)
const usage = ref(null)
const usageScope = computed(() => usage.value?.owner_id === '*' ? '全站' : '本人')
const errors = ref({})
const loading = ref(true)
const loadingQuality = ref(true)
const busy = computed(() => loading.value || loadingQuality.value)

// 总览、轨迹和观测有独立的权限。单个接口失败时仍可查看其余结果。
async function loadPart(key, request, target, fallback = null) {
  try {
    target.value = await request()
  } catch (e) {
    target.value = fallback
    errors.value[key] = e.message || '读取失败'
  }
}

async function refresh() {
  errors.value = {}
  loading.value = true
  loadingQuality.value = canMonitor.value
  const primary = [loadPart('stats', api.stats, stats)]
  if (canReadTraces.value) {
    primary.push(loadPart('traces', async () => ((await api.traces()).sessions || []).slice(0, 6), sessions, []))
  }
  const metrics = canMonitor.value ? [
    loadPart('quality', () => monitor.quality(24), quality),
    loadPart('cost', () => monitor.cost(24), cost),
    loadPart('usage', api.usage, usage)
  ] : []
  await Promise.all([
    Promise.all(primary).finally(() => { loading.value = false }),
    Promise.all(metrics).finally(() => { loadingQuality.value = false })
  ])
}
onMounted(refresh)

const parts = computed(() => {
  if (!stats.value) return []
  const entries = Object.entries(stats.value.by_part || {}).sort((a, b) => b[1] - a[1])
  // 后端的 by_part 对「没有编」的语料（20+ 部单行法与司法解释）给空串分组；
  // 直接渲染会得到一个无名条形。这里给显示名，不改数据本身。
  return entries.map(([name, count]) => ({
    name: name || '未分编（单行法与司法解释）',
    count
  }))
})

// 占总量比例：total 为 0 时给 0，避免 0/0 = NaN 在条形与百分比里扩散
function shareOf(count) {
  const total = Number(stats.value?.total || 0)
  return total > 0 ? count / total : 0
}

// 民法典七编 + 附则这一组是「按编」语义的；其余分组是单行法 / 司法解释（part 为空或整部法名）。
// 用编名白名单判定，避免把某部恰好叫「总则」的单行法算进民法典。
const CODE_PARTS = ['总则', '物权编', '合同编', '人格权编', '婚姻家庭编', '继承编', '侵权责任编', '附则']

const civilCodeCount = computed(() =>
  parts.value.filter(p => CODE_PARTS.includes(p.name)).reduce((a, p) => a + p.count, 0)
)
const singleLawCount = computed(() =>
  Math.max(0, Number(stats.value?.total || 0) - civilCodeCount.value)
)

// 仅显示可核实的运行时快照，旧版统计和分编数量不能推断覆盖。
const coverage = computed(() => {
  const c = stats.value?.corpus_coverage
  if (!c || !['complete', 'incomplete'].includes(c.status) || !Array.isArray(c.gaps)) return null
  const validCount = (n, total) => Number.isSafeInteger(n) && Number.isSafeInteger(total) &&
    total > 0 && n >= 0 && n <= total
  if (!validCount(c.complete_laws, c.expected_laws) || !validCount(c.covered_articles, c.expected_articles)) return null
  if (c.gaps.length !== c.expected_laws - c.complete_laws) return null
  if (c.status === 'complete') {
    return !c.gaps.length && c.covered_articles === c.expected_articles ? c : null
  }
  if (!c.gaps.length || !c.gaps.every(g => typeof g?.law_abbr === 'string' && g.law_abbr.trim() &&
    validCount(g.covered, g.expected) && g.missing === g.expected - g.covered && g.missing > 0)) return null
  const missing = c.gaps.reduce((sum, g) => sum + g.missing, 0)
  return missing === c.expected_articles - c.covered_articles ? c : null
})

function deliveryStatus(status) {
  if (!status) return { cls: 'neutral', text: '结果待确认' }
  return status === 'give_up' ? { cls: 'warn', text: '未能作答' } : statusMeta(status === 'pass' ? 'passed' : status)
}

function configLabel(enabled) {
  return typeof enabled === 'boolean' ? (enabled ? '已启用' : '未启用') : '未知'
}

// 「质量与成本」横向摘要：四段来自同一个观测窗口，用 pipeline 读成一条链路
const flow = computed(() => {
  const q = quality.value
  if (!q || q.available === false) return []
  const fraction = (n, total) => total && n != null ? `${fmtInt(n)} / ${fmtInt(total)}` : '暂无样本'
  const retry = q.retry_rate_denominator ? fmtPct(q.retry_rate) : '—'
  const degrade = q.degrade_rate_denominator
  return [
    { label: '已结束请求', value: fmtInt(q.total), foot: `再次交卷 ${retry}（${fraction(q.retry_count, q.retry_rate_denominator)}）`, hot: true },
    { label: '降级率', value: fmtPct(degrade ? q.degrade_rate : null), foot: `降级 / 可用请求　${fraction(q.status?.degraded, degrade)}` },
    { label: '放弃作答率', value: fmtPct(q.total ? q.refusal_rate : null), foot: `放弃 ${fraction(q.status?.give_up, q.total)}，出错 ${fmtPct(q.total ? q.error_rate : null)}（${fraction(q.status?.error, q.total)}）` },
    {
      label: '响应时间 P50 / P95',
      value: `${fmtMs(q.latency_ms?.p50)} / ${fmtMs(q.latency_ms?.p95)}`,
      foot: `输入 ${fmtInt(q.tokens?.in)} / 输出 ${fmtInt(q.tokens?.out)} token`
    }
  ]
})

const statusLine = computed(() => {
  if (!stats.value) return '—'
  const entries = Object.entries(stats.value.by_status || {})
  if (!entries.length) return '未标注'
  return entries.map(([k, v]) => `${k} ${v}`).join(' · ')
})

const longestLine = computed(() => {
  const list = stats.value?.longest || []
  if (!list.length) return '—'
  return list
    .map(x => `${String(x.id).replace('#', '')}（${x.char_len} 字）`)
    .join('，')
})

// 成本两态：priced=null 表示计价表里没有该模型；total 缺失时不能直接 toFixed
const costLine = computed(() => {
  const c = cost.value
  if (!c || c.available === false) return '暂无数据'
  if (!c.priced || typeof c.total !== 'number') return '未计价'
  return `${c.total.toFixed(2)} ${c.currency || ''}`.trim()
})
</script>

<template>
  <section class="dashboard" aria-labelledby="dash-title" :aria-busy="busy">
    <header class="section-heading dash-title">
      <h1 id="dash-title">总览</h1>
      <button type="button" class="btn ghost" :disabled="busy" @click="refresh">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 10a8 8 0 1 0-1 6M20 4v6h-6"/></svg>
        {{ busy ? '刷新中…' : '刷新' }}
      </button>
    </header>
    <nav v-if="shortcuts.length" class="dash-shortcuts" aria-label="常用操作">
      <router-link v-for="item in shortcuts" :key="item.to" :to="item.to">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path :d="item.icon"/></svg>
        <svg class="dash-arrow" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14m-6-6 6 6-6 6"/></svg>
        <strong>{{ item.label }}</strong>
        <small>{{ item.desc }}</small>
      </router-link>
    </nav>

    <div v-if="coverage?.gaps.length" class="coverage-gaps" role="status">
      <h2>法源缺口</h2>
      <ul>
        <li v-for="gap in coverage.gaps" :key="gap.law_abbr" class="small">
          <strong>{{ gap.law_abbr }}</strong>
          <span>已覆盖 {{ fmtInt(gap.covered) }}/{{ fmtInt(gap.expected) }} 条 · 缺 {{ fmtInt(gap.missing) }} 条</span>
        </li>
      </ul>
    </div>

    <div v-if="loading && !stats && !sessions.length" class="dash-loading" role="status">
      正在读取总览…
      <div class="skeleton"></div>
      <div class="skeleton"></div>
    </div>

    <div v-else class="dash-data" :class="{ 'with-traces': canReadTraces }">
      <section v-if="canReadTraces" class="dash-recent">
        <header class="section-heading">
          <h2>作答记录</h2>
          <router-link to="/admin/traces">查看全部记录</router-link>
        </header>
        <div v-if="errors.traces" role="alert" class="state-err">
          作答记录读取失败，{{ errors.traces }}
          <button class="btn sm" :disabled="busy" @click="refresh">重试</button>
        </div>
        <div v-else-if="!sessions.length" class="recent-empty">
          <svg viewBox="0 0 48 48" aria-hidden="true">
            <path d="M7 8h24a4 4 0 0 1 4 4v16a4 4 0 0 1-4 4H14l-9 7V10a2 2 0 0 1 2-2Z" fill="var(--accent-soft)" stroke="none"/>
            <path d="M12 16h16m-16 7h8"/>
            <circle cx="34" cy="31" r="10" fill="var(--panel)"/><path d="M34 26v5l4 2"/>
          </svg>
          <p>暂无作答记录</p>
          <router-link to="/">发起咨询</router-link>
        </div>
        <ul v-else class="recent-list">
          <li v-for="s in sessions" :key="s.session">
            <router-link :to="{ path: '/admin/traces', query: { session: s.session } }">
              <span class="recent-detail">
                <strong :title="s.question">{{ s.question || '未记录问题' }}</strong>
                <small>
                  <!-- 轨迹的 ts 是相对本轮起点的秒数。 -->
                  <span v-if="Number.isFinite(s.last_ts)">耗时 {{ fmtMs(Math.round(s.last_ts * 1000)) }}</span>
                  <span>{{ s.rounds }} 轮检索 · {{ s.events }} 步</span>
                  <span class="record-session mono" :title="s.session">{{ s.session }}</span>
                </small>
              </span>
              <span class="tag" :class="deliveryStatus(s.status).cls">{{ deliveryStatus(s.status).text }}</span>
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>
            </router-link>
          </li>
        </ul>
      </section>

      <section class="dash-corpus">
        <header class="section-heading">
          <h2>法条库</h2>
          <router-link v-if="auth.has('admin.corpus')" to="/admin/corpus">浏览原文</router-link>
        </header>
        <div v-if="errors.stats" class="state-err" role="alert">
          法条统计读取失败，{{ errors.stats }}
          <button class="btn sm" :disabled="busy" @click="refresh">重试</button>
        </div>
        <div v-else-if="stats" class="corpus-summary">
          <div class="library-total"><strong>{{ fmtInt(stats.total) }}</strong> 条法条</div>
          <template v-if="parts.length && stats.total">
            <div class="library-meter" aria-hidden="true">
              <span :style="{ width: shareOf(civilCodeCount) * 100 + '%' }"></span>
            </div>
            <dl>
              <dt>民法典</dt><dd>{{ fmtInt(civilCodeCount) }} 条</dd>
              <dt>其他法律与司法解释</dt><dd>{{ fmtInt(singleLawCount) }} 条</dd>
            </dl>
          </template>
          <p v-if="coverage" class="coverage-note">
            <span :class="coverage.status === 'complete' ? 'ok-text' : 'warn-text'">
              {{ coverage.status === 'complete' ? '覆盖完整' : '覆盖有缺口' }}
            </span>
            <span>完整法源 {{ fmtInt(coverage.complete_laws) }}/{{ fmtInt(coverage.expected_laws) }} 部</span>
            <span>已覆盖 {{ fmtInt(coverage.covered_articles) }}/{{ fmtInt(coverage.expected_articles) }} 条</span>
          </p>
          <p v-else class="coverage-note">运行时覆盖尚未核实</p>
        </div>
      </section>
    </div>

    <section v-if="canMonitor && quality?.available !== false && quality?.total > 0" class="dash-quality">
      <header class="section-heading">
        <h2>质量与成本 <small>近 24 小时</small></h2>
        <router-link to="/obs/overview">运行概况</router-link>
      </header>
      <div class="pipeline" role="group" aria-label="近 24 小时质量指标">
        <div v-for="s in flow" :key="s.label" class="stage" :class="{ hot: s.hot }">
          <div class="s-label">{{ s.label }}</div>
          <div class="s-value">{{ s.value }}</div>
          <div class="small dim">{{ s.foot }}</div>
        </div>
      </div>
      <div class="quality-foot">
        <span>平均 {{ quality.avg_rounds }} 轮</span>
        <span v-if="usage">
          {{ usageScope }}今日调用 {{ fmtInt(usage.requests) }} 次，消耗 {{ fmtInt(usage.tokens) }} 个 token
        </span>
        <span v-else-if="errors.usage">今日用量读取失败</span>
        <span>近 24 小时估算成本 {{ errors.cost ? '读取失败' : costLine }}</span>
      </div>
    </section>
    <p v-else-if="canMonitor" class="report-state" role="status">
      <router-link to="/obs/overview">运行概况</router-link>
      {{ errors.quality ? '观测数据读取失败' : loadingQuality ? '正在读取观测数据…' : quality?.available === false ? '观测数据暂不可用' : '近 24 小时暂无已结束请求' }}
      <button v-if="errors.quality" type="button" class="btn sm" :disabled="busy" @click="refresh">重试</button>
    </p>

    <details v-if="stats" class="dash-assets">
      <summary>
        法条库与运行设置
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>
      </summary>
      <div class="split" style="margin-bottom: var(--sp-3)">
        <div class="card tight">
          <div class="card-head">
            编章分布
            <span class="hint">按收录量排序</span>
          </div>
          <div class="card-body">
            <div v-if="!parts.length" class="empty sm">暂无分编数据</div>
            <div v-for="p in (showAllParts ? parts : parts.slice(0, 5))" :key="p.name" class="meter-row">
              <div class="meter-head">
                <!-- 司法解释全名可达 50+ 字，整段铺开会把行高撑到三行、把条形压成一条缝。
                     收成单行省略 + title 全文：条形要表达的是「相对多少」，
                     读全名是点开之后的动作，不是扫一眼时的动作。 -->
                <span class="small strong part-name" :title="p.name">{{ p.name }}</span>
                <span class="small mono dim nowrap">{{ p.count }}</span>
              </div>
              <div class="meter">
                <div class="bar-track">
                  <div class="bar-fill" :style="{ width: shareOf(p.count) * 100 + '%' }"></div>
                </div>
                <span class="val">{{ fmtPct(shareOf(p.count)) }}</span>
              </div>
            </div>
            <button v-if="parts.length > 5" type="button" class="btn sm ghost part-toggle" :aria-expanded="showAllParts" @click="showAllParts = !showAllParts">
              {{ showAllParts ? '收起分布' : '查看全部 ' + parts.length + ' 个分组' }}
            </button>
          </div>
        </div>

        <div class="card tight">
          <div class="card-head">当前配置 <span class="hint">实时运行状态未知</span></div>
          <div class="card-body">
            <div class="kv">
              <span class="k">语义检索</span><span class="v">{{ configLabel(stats.index?.vector_enabled) }}</span>
              <span class="k">结果重排</span><span class="v">{{ configLabel(stats.index?.rerank_enabled) }}</span>
              <span class="k">模型服务</span><span class="v">{{ stats.provider?.provider }}</span>
              <span class="k">当前模型</span><span class="v mono small">{{ stats.provider?.model }}</span>
              <span class="k">法条时效</span><span class="v small">{{ statusLine }}</span>
              <span class="k">最长法条</span><span class="v small">{{ longestLine }}</span>
            </div>

          </div>
        </div>
      </div>
    </details>
  </section>
</template>

<style scoped>
.dashboard {
  background: var(--panel);
  border-radius: var(--radius-xl);
  padding: 24px clamp(20px, 2.4vw, 36px) 18px;
  min-height: calc(100dvh - var(--head-h) - 20px);
  overflow-wrap: anywhere;
}
.dashboard svg {
  flex: none;
  width: 19px;
  height: 19px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.75;
  stroke-linecap: round;
  stroke-linejoin: round;
}
.section-heading { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 14px; }
.section-heading h1 { font-size: 28px; font-weight: 500; }
.section-heading h2, .coverage-gaps h2 { font-size: 19px; font-weight: 500; }
.section-heading h2 small { margin-left: 6px; color: var(--dim); font-size: 13px; }
.section-heading a, .recent-empty a, .report-state a { color: var(--accent); font-size: 14px; font-weight: 500; padding: 6px 0; }
.section-heading a:hover, .recent-empty a:hover, .report-state a:hover { text-decoration: underline; text-underline-offset: 3px; }
.dash-title { margin-bottom: 20px; }
.dash-shortcuts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(190px, 100%),1fr));
  gap: 14px;
  margin-bottom: 28px;
}
.dash-shortcuts a {
  color: var(--text);
  display: grid;
  grid-template-columns: 1fr auto;
  align-content: start;
  min-width: 0;
  padding: 18px 20px;
  border-radius: var(--radius-lg);
  background: var(--panel-2);
  transition: background var(--dur-fast), box-shadow var(--dur-fast);
}
.dash-shortcuts a:hover { background: var(--panel-3); box-shadow: var(--shadow-1); }
.dash-shortcuts svg { width: 24px; height: 24px; color: var(--accent); }
.dash-shortcuts .dash-arrow { width: 19px; height: 19px; color: var(--dim); }
.dash-shortcuts strong, .dash-shortcuts small { grid-column: 1 / -1; }
.dash-shortcuts strong { font-size: 16px; font-weight: 550; margin-top: 12px; }
.dash-shortcuts small { color: var(--dim); font-size: 13px; }
.dash-shortcuts a:first-child { background: var(--accent-soft); color: var(--accent-on-soft); }
.dash-shortcuts a:first-child:hover { background: color-mix(in srgb, var(--accent-soft), var(--accent-line) 32%); }
.dash-shortcuts a:first-child :is(small, svg) { color: var(--accent-on-soft); }
.coverage-gaps { padding: 16px; border-radius: var(--radius); margin-bottom: 24px; background: var(--warn-soft); color: var(--warn); }
.coverage-gaps li { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 4px 12px; margin-top: 8px; }
.dash-loading { display: grid; gap: 12px; padding: 24px 0; color: var(--dim); font-size: 14px; }
.dash-data { display: grid; gap: 24px 32px; margin-bottom: 16px; grid-template-columns: minmax(0, 1fr); }
.dash-data.with-traces { grid-template-columns: minmax(0, 1.9fr) minmax(278px, 1fr); }
.dash-data > section { min-width: 0; display: flex; flex-direction: column; }
.recent-empty {
  flex: 1;
  display: grid;
  place-items: center;
  align-content: center;
  gap: 4px;
  min-height: 144px;
  background: var(--bg);
  border-radius: var(--radius-lg);
  color: var(--muted);
  font-size: 14px;
}
.recent-empty svg { width: 48px; height: 48px; color: var(--accent); margin-bottom: 6px; }
.recent-list { list-style: none; }
.recent-list li + li { border-top: 1px solid var(--line-soft); }
.recent-list a { display: flex; align-items: center; gap: 12px; margin-inline: -8px; padding: 10px 8px; border-radius: var(--radius); color: var(--text); }
.recent-list a:hover { background: var(--panel-2); }
.recent-list svg { color: var(--dim); }
.recent-detail { flex: 1; min-width: 0; }
.recent-detail strong, .record-session { display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.recent-detail strong { font-size: 15px; font-weight: 500; }
.recent-detail small { display: flex; gap: 0 14px; align-items: baseline; color: var(--dim); font-size: 12px; white-space: nowrap; }
.record-session { min-width: 0; font-size: 12px; }
.corpus-summary { padding: 18px 22px; border-radius: var(--radius-lg); background: var(--bg); font-size: 14px; color: var(--muted); }
.library-total strong { color: var(--text); font-size: 32px; font-weight: 500; margin-right: 4px; line-height: 1.3; }
.library-meter { height: 10px; background: var(--accent-line); border-radius: var(--radius-full); overflow: hidden; margin: 14px 0; }
.library-meter span { display: block; height: 100%; background: var(--accent-fill); }
.corpus-summary dl { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 6px 12px; font-size: 13px; margin: 0; }
.corpus-summary dt::before { content: ''; display: inline-block; width: 9px; height: 9px; border-radius: 50%; margin-right: 8px; background: var(--accent-fill); }
.corpus-summary dt + dd + dt::before { background: var(--accent-line); }
.corpus-summary dd { margin: 0; text-align: right; font-variant-numeric: tabular-nums; }
.coverage-note { display: flex; flex-wrap: wrap; gap: 2px 10px; margin-top: 14px; color: var(--dim); font-size: 13px; }
.coverage-note span:first-child { flex-basis: 100%; font-weight: 550; }
.dash-quality { margin: 28px 0 18px; }
.pipeline { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); }
.pipeline .stage { min-width: 0; overflow-wrap: anywhere; }
.pipeline .s-value { margin: 6px 0; }
.quality-foot, .report-state { display: flex; gap: 4px 16px; flex-wrap: wrap; font-size: 13px; color: var(--dim); align-items: center; padding: 10px 0; }
.report-state { margin-bottom: 8px; }
.dash-assets { border-top: 1px solid var(--line); }
.dash-assets summary { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 16px 0; font-weight: 500; cursor: pointer; list-style: none; }
.dash-assets summary::-webkit-details-marker { display: none; }
.dash-assets[open] summary svg { transform: rotate(180deg); }
.dash-assets .card { background: var(--panel-2); }
.part-toggle { margin-top: 12px; }
.part-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
@media (max-width: 1170px) {
  .pipeline { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .dash-shortcuts { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .dash-shortcuts a:only-child { grid-column: 1 / -1; }
  .dash-data.with-traces { gap: 20px; grid-template-columns: minmax(0, 1fr) 270px; }
  .record-session { display: none; }
}
@media (max-width: 720px) {
  .dashboard { border-radius: var(--radius-lg); padding: 16px; }
  .section-heading { margin-bottom: 12px; }
  .section-heading h1 { font-size: 24px; }
  .section-heading h2 { font-size: 17px; }
  .section-heading a { font-size: 13px; }
  .dash-data.with-traces { grid-template-columns: minmax(0, 1fr); }
  .dash-shortcuts { gap: 10px; margin-bottom: 18px; }
  .dash-shortcuts a { padding: 14px; border-radius: var(--radius); }
  .dash-shortcuts strong { font-size: 15px; margin-top: 8px; }
  .dash-shortcuts small { display: none; }
  .recent-list a { gap: 6px; }
  .recent-detail small { flex-wrap: wrap; gap: 0 8px; }
  .recent-list svg { display: none; }
  .corpus-summary { padding: 16px; }
  .pipeline { grid-template-columns: minmax(0, 1fr); }
  .dash-assets .kv { grid-template-columns: 62px minmax(0, 1fr); }
}
</style>
