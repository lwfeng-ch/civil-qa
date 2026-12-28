<script setup>
/**
 * 概览。
 *
 * 信息层级（改造前是「四张指标 + 两张卡 + 一张表」平铺，读者不知道该先看哪一条）：
 *   ① 指标账本：语料与索引的静态事实（.stat，细线分隔，不是四张卡）；
 *   ② 质量与成本：一条 .pipeline 横向摘要（问答量 → 降级率 → 拒答 → P50/P95），
 *      紧贴账本之下，读作「首屏数字」的延伸，而不是第二组四张指标卡——
 *      这四段是同一条链路上的四个位置，横向读才是流程；
 *   ③ 双栏：左「编章分布」（语料结构），右「运行环境」（当前生效配置）；
 *   ④ 最近运行表格，行可点/可回车，带着 ?session= 深链跳到「运行轨迹」的对应那一条。
 *
 * 状态四态齐全：加载 / 错误（.state-err 带原因）/ 空 / 有数据。
 * 颜色零内联：一律 var(--token) 或 .ok-text/.warn-text/.err-text 一类的组件类。
 */
import { onMounted, ref, computed } from 'vue'
import { useRouter } from 'vue-router'
import { api, statusMeta, fmtPct, fmtInt, fmtMs, monitor } from '../api'

const router = useRouter()

const stats = ref(null)
const sessions = ref([])
const quality = ref(null)
const cost = ref(null)
const usage = ref(null)
const err = ref('')
const loading = ref(true)
// 质量/成本是旁路数据源：观测层没开时它必然是空的，不能让整页变成错误态
const qualityErr = ref('')

const parts = computed(() => {
  if (!stats.value) return []
  const entries = Object.entries(stats.value.by_part || {})
  const max = Math.max(1, ...entries.map(([, v]) => v))
  // 后端的 by_part 对「没有编」的语料（20+ 部单行法与司法解释）给空串分组；
  // 直接渲染会得到一个无名条形。这里给显示名，不改数据本身。
  return entries.map(([name, count]) => ({
    name: name || '未分编（单行法与司法解释）',
    count,
    pct: (count / max) * 100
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
      label: '响应时间 典型 / 较慢',
      value: `${fmtMs(q.latency_ms.p50)} / ${fmtMs(q.latency_ms.p95)}`,
      foot: `消耗 ${fmtInt(q.tokens.in)} 读 / ${fmtInt(q.tokens.out)} 写`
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
    .map(x => `${String(x.id).replace('《民法典》#', '第')} 条（${x.char_len} 字）`)
    .join('，')
})

function openTrace(s) {
  router.push(`/admin/traces?session=${encodeURIComponent(s.session)}`)
}

// 成本两态：priced=null 表示计价表里没有该模型；total 缺失时不能直接 toFixed
const costLine = computed(() => {
  const c = cost.value
  if (!c || !c.priced || typeof c.total !== 'number') return '未计价'
  return `¥${c.total.toFixed(2)}`
})

onMounted(async () => {
  try {
    const [s, t] = await Promise.all([api.stats(), api.traces()])
    stats.value = s
    sessions.value = (t.sessions || []).slice(0, 6)
  } catch (e) {
    err.value = e.message
  } finally {
    loading.value = false
  }
  // 质量卡与主信息解耦：观测层没开时只是这一段空着，不阻塞上面已经拿到的语料事实
  try {
    const [q, c, u] = await Promise.all([monitor.quality(24), monitor.cost(24), api.usage()])
    quality.value = q
    cost.value = c
    usage.value = u
  } catch (e) {
    qualityErr.value = e.message
  }
})

async function retry() {
  loading.value = true
  err.value = ''
  qualityErr.value = ''
  try {
    const [s, t] = await Promise.all([api.stats(), api.traces()])
    stats.value = s
    sessions.value = (t.sessions || []).slice(0, 6)
    try {
      const [q, c, u] = await Promise.all([monitor.quality(24), monitor.cost(24), api.usage()])
      quality.value = q
      cost.value = c
      usage.value = u
    } catch (e) {
      qualityErr.value = e.message
    }
  } catch (e) {
    err.value = e.message
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <!-- 错误态：带原因 + 下一步动作，而不是一个空白页 -->
  <div v-if="err" class="card">
    <div class="state-err" role="alert">
      <span class="strong">概览加载失败</span>
      <span class="small">{{ err }}</span>
    </div>
    <div class="empty">
      法条数据或作答记录暂时读不到。请稍后重试；若持续出现，请联系系统管理员检查法条库是否完好。
      <div style="margin-top: var(--sp-2)">
        <button class="btn sm" @click="retry">重试</button>
      </div>
    </div>
  </div>

  <!-- 加载态：骨架 + 说明，比「加载中…」更能说明马上有什么 -->
  <div v-else-if="loading" class="card">
    <div class="card-body">
      <span class="skeleton" style="display: block; width: 38%"></span>
      <span class="skeleton" style="display: block; width: 64%; margin-top: var(--sp-3)"></span>
      <span class="skeleton" style="display: block; width: 51%; margin-top: var(--sp-3)"></span>
    </div>
    <div class="empty sm">正在读取法条统计与最近作答…</div>
  </div>

  <template v-else>
    <!-- ① 数据库收录、当前加载的条号和配置分别呈现 -->
    <div class="grid corpus-stats" style="margin-bottom: var(--sp-4)">
      <div class="stat accent">
        <div class="label">数据库收录</div>
        <div class="value">{{ fmtInt(stats.total) }} 条</div>
        <div v-if="parts.length" class="foot">
          民法典 {{ fmtInt(civilCodeCount) }} 条
          <template v-if="singleLawCount"> · 其他法律与司法解释 {{ fmtInt(singleLawCount) }} 条</template>
        </div>
      </div>
      <div class="stat">
        <div class="label">运行时覆盖</div>
        <template v-if="coverage">
          <div class="value sm">{{ coverage.status === 'complete' ? '完整' : '有缺口' }}</div>
          <div class="foot">
            完整法源 {{ fmtInt(coverage.complete_laws) }}/{{ fmtInt(coverage.expected_laws) }} 部 ·
            已覆盖 {{ fmtInt(coverage.covered_articles) }}/{{ fmtInt(coverage.expected_articles) }} 条
          </div>
        </template>
        <template v-else>
          <div class="value sm">未核实</div>
          <div class="foot">暂无已加载条文的核对结果</div>
        </template>
      </div>
      <div class="stat">
        <div class="label">检索配置</div>
        <div class="row wrap" style="padding-top: var(--sp-1)">
          <span class="tag neutral">语义检索 {{ configLabel(stats.index?.vector_enabled) }}</span>
          <span class="tag neutral">结果重排 {{ configLabel(stats.index?.rerank_enabled) }}</span>
        </div>
        <div class="foot">仅显示配置，实时运行状态未知</div>
      </div>
    </div>
    <div v-if="coverage?.gaps.length" class="card tight coverage-gaps" style="margin-bottom: var(--sp-3)">
      <div class="card-head">法源缺口 <span class="hint">已覆盖 / 应有条数</span></div>
      <ul class="card-body">
        <li v-for="gap in coverage.gaps" :key="gap.law_abbr" class="small">
          <span class="strong">{{ gap.law_abbr }}</span>
          <span>{{ fmtInt(gap.covered) }}/{{ fmtInt(gap.expected) }} 条 · 缺 {{ fmtInt(gap.missing) }} 条</span>
        </li>
      </ul>
    </div>

    <!-- ② 质量与成本：一条横向链路，紧跟账本，读作首屏数字的延伸 -->
    <div class="card tight" style="margin-bottom: var(--sp-3)">
      <div class="card-head">
        质量与成本
        <span class="hint">近 24 小时 · 来自观测库</span>
      </div>
      <div class="card-body">
        <div v-if="qualityErr" class="state-err" role="alert">
          <span class="strong">观测数据读取失败</span>
          <span class="small">{{ qualityErr }}</span>
        </div>
        <div v-else-if="!quality" class="empty sm">正在读取观测库…</div>
        <div v-else-if="quality.available === false" class="empty">
          本次部署未开启运行数据记录，因此这里没有质量与耗时统计。
          下方「条文总览」和「作答记录」不受影响，仍可正常查看。
        </div>
        <template v-else>
          <div
            class="pipeline"
            role="group"
            :aria-label="`近 24 小时，${flow.map(item => `${item.label} ${item.value}，${item.foot}`).join('，')}`"
          >
            <div v-for="s in flow" :key="s.label" class="stage" :class="{ hot: s.hot }">
              <div class="s-label">{{ s.label }}</div>
              <div class="s-value">{{ s.value }}</div>
              <div class="small dim">{{ s.foot }}</div>
            </div>
          </div>
          <div class="divider"></div>
          <div class="row wrap between">
            <span class="small dim">
              均 {{ quality.avg_rounds }} 轮 · 今日调用 {{ fmtInt(usage?.requests || 0) }} 次 ·
              消耗 {{ fmtInt(usage?.tokens || 0) }} 个单位
            </span>
            <span class="small">
              <span class="dim">今日成本（估算）</span>
              <span class="mono strong" style="margin-left: var(--sp-2)">{{ costLine }}</span>
            </span>
          </div>
        </template>
      </div>
    </div>

    <!-- ③ 双栏：语料结构（左） + 运行环境（右） -->
    <div class="split" style="margin-bottom: var(--sp-3)">
      <div class="card tight">
        <div class="card-head">
          编章分布
          <span class="hint">条形按最大值归一 · 右侧为占总量比例</span>
        </div>
        <div class="card-body">
          <div v-if="!parts.length" class="empty sm">语料库为空，先执行 ingest 建库</div>
          <div v-for="p in parts" :key="p.name" class="meter-row">
            <div class="meter-head">
              <!-- 司法解释全名可达 50+ 字，整段铺开会把行高撑到三行、把条形压成一条缝。
                   收成单行省略 + title 全文：条形要表达的是「相对多少」，
                   读全名是点开之后的动作，不是扫一眼时的动作。 -->
              <span class="small strong part-name" :title="p.name">{{ p.name }}</span>
              <span class="small mono dim nowrap">{{ p.count }}</span>
            </div>
            <div class="meter">
              <div class="bar-track">
                <div class="bar-fill" :style="{ width: p.pct + '%' }"></div>
              </div>
              <span class="val">{{ fmtPct(shareOf(p.count)) }}</span>
            </div>
          </div>
        </div>
      </div>

      <div class="card tight">
        <div class="card-head">当前配置 <span class="hint">正在生效的设置</span></div>
        <div class="card-body">
          <div class="kv">
            <span class="k">模型服务</span><span class="v">{{ stats.provider.provider }}</span>
            <span class="k">当前模型</span><span class="v mono small">{{ stats.provider.model }}</span>
            <span class="k">法条时效</span><span class="v small">{{ statusLine }}</span>
            <span class="k">最长法条</span><span class="v small">{{ longestLine }}</span>
          </div>
          <div class="divider"></div>
          <div class="row wrap">
            <router-link to="/admin/bench" class="btn sm primary">去测试台</router-link>
            <router-link to="/admin/retrieval" class="btn sm">检索调试</router-link>
            <router-link to="/admin/eval" class="btn sm">跑评测</router-link>
          </div>
        </div>
      </div>
    </div>

    <!-- ④ 最近运行 -->
    <div class="card tight">
      <div class="card-head">
        最近作答
        <span class="hint">点击任意一行查看详情</span>
      </div>
      <div v-if="!sessions.length" class="empty">
        还没有作答记录。
        可以在 <router-link to="/admin/bench">问答测试台</router-link> 试一次，
        或直接到 <router-link to="/">问答页</router-link> 提一个问题。
      </div>
      <div v-else class="table-scroll">
        <table class="table">
          <caption>最近 6 次作答（最新的在最上面）</caption>
          <thead>
            <tr>
              <th>会话</th><th>问题</th><th>结果</th>
              <th class="num">查找轮次</th><th class="num">步骤</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="s in sessions"
              :key="s.session"
              class="rowlink"
              tabindex="0"
              @click="openTrace(s)"
              @keydown.enter="openTrace(s)"
            >
              <td class="mono dim">{{ s.session }}</td>
              <td class="strong">{{ s.question || '—' }}</td>
              <td><span class="tag" :class="statusMeta(s.status).cls">{{ statusMeta(s.status).text }}</span></td>
              <td class="num">{{ s.rounds }}</td>
              <td class="num">{{ s.events }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </template>
</template>

<style scoped>
.corpus-stats { grid-template-columns: repeat(auto-fit, minmax(min(17rem, 100%), 1fr)); }
.corpus-stats .stat, .coverage-gaps li { min-width: 0; overflow-wrap: anywhere; }
.coverage-gaps ul { margin: 0; }
.coverage-gaps li {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: var(--sp-1) var(--sp-3);
}
.coverage-gaps li + li { margin-top: var(--sp-2); }
.pipeline { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(210px, 100%), 1fr)); }
.pipeline .stage { min-width: 0; overflow-wrap: anywhere; }
/* 编章分布的名称列：允许收缩 + 单行省略，否则超长司法解释名会把整行撑高。
   min-width:0 是 flex 子项能真正收缩的前提（默认 min-width:auto 会拒绝收缩）。 */
.part-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.meter-head { min-width: 0; }
</style>
