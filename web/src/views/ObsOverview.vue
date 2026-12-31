<script setup>
/**
 * 指标看板。
 *
 * 首屏要回答的是「现在正常吗 / 哪里不对」，所以顺序是：
 *   健康判定条（请求 → 通过 → 降级拒答 → 失败）→ 四指标账本 → 趋势与分布 → 明细。
 * 改造前健康信息只能从「状态分布」卡片底部的一堆 chip 里拼，判读成本太高。
 *
 * 口径说明（写进页面而不是只留在注释里，读页面的人也要看到）：
 *   - 通过率照抄后端 quality.pass_rate（按已结束链路计），不在前端重算；
 *   - 健康条的「失败」段只计 error + blocked，「降级/拒答」段计 degraded + give_up，
 *     三段相加等于已结束链路数；后端 traces.failed 把降级与拒答也算作失败，
 *     因此下方账本脚注仍照抄后端字段，两处口径差异在卡片脚注里说明，不合并成一个数。
 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { CALL_LABEL, KIND_LABEL, fmtInt, fmtMs, fmtPct, monitor, statusMeta } from '../api'
import TraceRow from '../components/TraceRow.vue'
import DeliveryPanel from '../components/DeliveryPanel.vue'

const router = useRouter()

const RANGES = [
  { v: 1, label: '1 小时' },
  { v: 6, label: '6 小时' },
  { v: 24, label: '24 小时' },
  { v: 168, label: '7 天' }
]

const range = ref(24)
const ov = ref(null)
const series = ref([])
const st = ref(null)
const err = ref('')
const loading = ref(true)

const rangeLabel = computed(() => RANGES.find(r => r.v === range.value)?.label || `${range.value} 小时`)
const peak = computed(() => Math.max(1, ...series.value.map(b => b.traces)))
const seriesFails = computed(() => series.value.reduce((s, b) => s + (b.failed || 0), 0))
const hasSeries = computed(() => series.value.some(b => b.traces > 0))

// 后端 traces.by_status 是唯一事实源；下面的分段只做求和，不重估
const byStatus = computed(() => ov.value?.traces?.by_status || {})
const sumOf = (keys) => keys.reduce((s, k) => s + (byStatus.value[k] || 0), 0)

const total = computed(() => ov.value?.traces?.total || 0)
/* 「通过」要同时认两种状态名：
   - 问答链路（chat/qa/eval）结束于 `passed`；
   - 外部调用链路（kind=external）结束于 `ok`。
   后端 traces.passed 只统计前者，如果这里也照抄，就会出现
   「请求 10 · 通过 0 · 失败 0」却判「正常」的自相矛盾画面
   （实测数据里 24h 内全是 external 链路，就踩到了这个洞）。
   traces.passed 本身不改口径，页面脚注照旧引用它。 */
const passedCount = computed(() => sumOf(['passed', 'ok']))
const softenedCount = computed(() => sumOf(['degraded', 'give_up']))
const failedCount = computed(() => sumOf(['error', 'blocked']))
const runningCount = computed(() => ov.value?.traces?.running || 0)
const finishedCount = computed(() => passedCount.value + softenedCount.value + failedCount.value)

const gates = computed(() => Object.entries(ov.value?.quality?.gates || {}))
const kinds = computed(() => Object.entries(ov.value?.traces?.by_kind || {}))

// 一句话结论 + 一句「哪里不对」，两行之内读完
const health = computed(() => {
  if (total.value && total.value === byStatus.value.cancelled) {
    return { cls: 'neutral', text: '已取消', why: '窗口内仅有取消的任务' }
  }
  if (!total.value) {
    return { cls: 'neutral', text: '无请求', why: '窗口内没有请求，指标与趋势都是空基线' }
  }
  // 全部仍在进行中：既不能说正常，也不能说异常
  if (!finishedCount.value && runningCount.value) {
    return {
      cls: 'info',
      text: '进行中',
      why: `${runningCount.value} 条链路尚未结束，结束后才会有通过率与降级率`
    }
  }
  if (failedCount.value) {
    return {
      cls: 'bad',
      text: '存在异常',
      why: `${failedCount.value} 条链路以异常或超范围结束，先看下方状态分布与最近链路`
    }
  }
  if (softenedCount.value || gates.value.length) {
    return {
      cls: 'warn',
      text: '有降级',
      why: `${softenedCount.value} 条链路走了降级或拒答${gates.value.length ? `，${gates.value.length} 类门控被触发` : ''}`
    }
  }
  return { cls: 'ok', text: '正常', why: '窗口内没有异常结束的链路，也没有门控触发' }
})

// 条的颜色跟着状态语义走：bad → 失败色，warn → 降级色，其余沿用默认强调色
function fillCls(cls) {
  return cls === 'bad' ? 'fill-bad' : cls === 'warn' ? 'fill-warn' : ''
}

const statusMax = computed(() => Math.max(1, ...Object.values(byStatus.value)))
const statusRows = computed(() => Object.entries(byStatus.value)
  .sort((a, b) => b[1] - a[1])
  .map(([k, v]) => {
    const meta = statusMeta(k)
    return { key: k, count: v, pct: (v / statusMax.value) * 100, text: meta.text, cls: meta.cls }
  }))

async function load() {
  loading.value = true
  err.value = ''
  try {
    // 先看观测层状态：被关闭时监控接口会 503，没必要再打两个必然失败的请求
    const s = await monitor.status()
    st.value = s
    if (!s.enabled) {
      ov.value = null
      series.value = []
      return
    }
    const [o, t] = await Promise.all([
      monitor.overview(range.value),
      monitor.timeseries(range.value, 24)
    ])
    ov.value = o
    series.value = t.buckets || []
  } catch (e) {
    err.value = e.message
  } finally {
    loading.value = false
  }
}

function setRange(v) {
  range.value = v
  load()
}

function openTrace(t) {
  router.push(`/obs/traces/${t.id}`)
}

onMounted(load)
</script>

<template>
  <DeliveryPanel />
  <div v-if="err" class="card">
    <div class="state-err" role="alert">
      <span>加载失败：{{ err }}</span>
      <span class="spacer"></span>
      <button class="btn sm" @click="load">重试</button>
    </div>
  </div>

  <div v-else-if="loading" class="card" aria-busy="true" aria-live="polite">
    <div class="sk-line skeleton" aria-hidden="true"></div>
    <div class="sk-block skeleton" aria-hidden="true"></div>
    <div class="sk-block skeleton" aria-hidden="true"></div>
    <div class="empty sm">正在读取观测库…</div>
  </div>

  <template v-else>
    <div v-if="st && !st.enabled" class="card">
      <div class="card-head">观测层未启用</div>
      <div class="card-body">
        <div class="banner">{{ st.hint }}</div>
        <div class="small muted body-gap">
          启用观测后可查看长期趋势和模型调用。近期任务和已有业务会话可独立查看。
        </div>
      </div>
    </div>

    <template v-else-if="ov">
      <div class="row wrap filter-row">
        <div class="seg" role="group" aria-label="统计窗口">
          <button
            v-for="r in RANGES"
            :key="r.v"
            type="button"
            :class="{ on: range === r.v }"
            :aria-pressed="range === r.v"
            @click="setRange(r.v)"
          >{{ r.label }}</button>
        </div>
        <div class="spacer"></div>
        <span class="small dim mono" v-if="st">
          {{ st.counts.obs_traces }} 链路 · {{ st.counts.obs_spans }} span · {{ st.size_kb }} KB
        </span>
        <button class="btn sm" :disabled="loading" @click="load">刷新</button>
      </div>

      <div class="card tight health-card">
        <div class="card-head">
          健康判定
          <span class="hint">{{ rangeLabel }} · 已结束链路 {{ finishedCount }} 条</span>
        </div>
        <div class="card-body">
          <div class="row wrap health-verdict">
            <span class="tag" :class="health.cls">{{ health.text }}</span>
            <span class="small muted">{{ health.why }}</span>
          </div>

          <div v-if="!total" class="empty sm">
            窗口内没有请求。去 <router-link to="/">问答页</router-link> 提一个问题，
            或在参数配置里确认观测层已启用。
          </div>

          <div
            v-else
            class="pipeline"
            role="img"
            :aria-label="`${rangeLabel}：请求 ${total} 条，通过 ${passedCount} 条，降级或拒答 ${softenedCount} 条，失败 ${failedCount} 条${runningCount ? `，进行中 ${runningCount} 条` : ''}`"
          >
            <div class="stage">
              <div class="s-label">请求</div>
              <div class="s-value">{{ fmtInt(total) }}</div>
            </div>
            <div class="stage">
              <div class="s-label">通过</div>
              <div class="s-value ok-text">{{ fmtInt(passedCount) }}</div>
            </div>
            <div class="stage">
              <div class="s-label">降级 / 拒答</div>
              <div class="s-value warn-text">{{ fmtInt(softenedCount) }}</div>
            </div>
            <div class="stage">
              <div class="s-label">失败</div>
              <div class="s-value err-text">{{ fmtInt(failedCount) }}</div>
            </div>
            <div v-if="runningCount" class="stage cold">
              <div class="s-label">进行中</div>
              <div class="s-value">{{ fmtInt(runningCount) }}</div>
            </div>
          </div>
        </div>

        <!-- 门控单列一行紧跟健康条：它是「哪里不对」的直接答案，不能混在标签堆里 -->
        <div class="card-foot gate-foot">
          <template v-if="gates.length">
            <span class="dim">门控触发</span>
            <span v-for="g in gates" :key="g[0]" class="tag warn">门控 {{ g[0] }} × {{ g[1] }}</span>
          </template>
          <span v-else class="dim">窗口内没有门控触发</span>
        </div>
        <div class="gate-note">
          失败段计异常与超范围，降级与拒答单列。已取消 {{ byStatus.cancelled || 0 }} 条，不计入作答结果。
        </div>
      </div>

      <div class="grid grid-4 stat-row">
        <div class="stat accent">
          <div class="label">请求总数</div>
          <div class="value">{{ fmtInt(ov.traces.total) }}</div>
          <div class="foot">
            通过 {{ fmtInt(passedCount) }} · 降级 {{ fmtInt(softenedCount) }}
            · 失败 {{ fmtInt(failedCount) }}
            <span v-if="runningCount"> · 进行中 {{ runningCount }}</span>
          </div>
        </div>
        <div class="stat">
          <div class="label">通过率</div>
          <div class="value">{{ fmtPct(ov.quality.pass_rate) }}</div>
          <div class="foot">
            后端只按 <span class="mono">passed</span> 计 · 会话 {{ ov.traces.sessions }}
          </div>
        </div>
        <div class="stat">
          <div class="label">P95 延迟</div>
          <div class="value">{{ fmtMs(ov.latency.p95) }}</div>
          <div class="foot">均值 {{ fmtMs(ov.latency.avg) }} · 最高 {{ fmtMs(ov.latency.max) }}</div>
        </div>
        <div class="stat">
          <div class="label">外部接口调用</div>
          <div class="value">{{ fmtInt(ov.external.total) }}</div>
          <div class="foot">失败 {{ ov.external.errors }} · 错误率 {{ fmtPct(ov.external.error_rate) }}</div>
        </div>
      </div>

      <div class="split">
        <div class="card tight">
          <div class="card-head">请求趋势 <span class="hint">按小时分桶 · 红段为失败</span></div>
          <div class="card-body">
            <div v-if="!hasSeries" class="empty sm">
              窗口内没有请求，趋势为空。换个更长的时间范围，或先去问答页产生一条记录。
            </div>
            <template v-else>
              <div
                class="spark"
                role="img"
                :aria-label="`${rangeLabel}请求趋势，共 ${total} 次请求，峰值 ${peak} 次，失败 ${seriesFails} 次`"
              >
                <div
                  v-for="(b, i) in series"
                  :key="i"
                  class="spark-col"
                  :title="`${b.label} 请求 ${b.traces} · 失败 ${b.failed} · 均耗时 ${b.avg_ms}ms`"
                >
                  <div
                    class="spark-bar"
                    :class="{ zero: !b.traces }"
                    :style="{ height: (b.traces / peak) * 100 + '%' }"
                  >
                    <div class="spark-fail" :style="{ height: b.traces ? (b.failed / b.traces) * 100 + '%' : '0%' }"></div>
                  </div>
                  <div class="spark-x" aria-hidden="true">{{ i % 4 === 0 ? b.label : '' }}</div>
                </div>
              </div>
              <div class="chart-legend">
                <span><i class="accent"></i>请求</span>
                <span><i class="bad"></i>失败</span>
                <span>峰值 {{ peak }} 次 · 失败合计 {{ seriesFails }} 次</span>
              </div>
            </template>
            <div class="divider"></div>
            <div class="grid grid-3">
              <div>
                <div class="small dim">Token 输入</div>
                <div class="mono strong">{{ fmtInt(ov.tokens.in) }}</div>
              </div>
              <div>
                <div class="small dim">Token 输出</div>
                <div class="mono strong">{{ fmtInt(ov.tokens.out) }}</div>
              </div>
              <div>
                <div class="small dim">编排估算</div>
                <div class="mono strong">{{ fmtInt(ov.tokens.estimated) }}</div>
              </div>
            </div>
          </div>
        </div>

        <div class="card tight">
          <div class="card-head">状态分布 <span class="hint">{{ rangeLabel }}内</span></div>
          <div class="card-body">
            <div v-if="!statusRows.length" class="empty sm">
              窗口内还没有链路。换个更长的时间范围，或去 <router-link to="/">问答页</router-link> 产生记录。
            </div>
            <div v-for="s in statusRows" :key="s.key" class="meter-row">
              <div class="meter-head">
                <span class="tag" :class="s.cls">{{ s.text }}</span>
                <span class="small mono dim">{{ s.count }}</span>
              </div>
              <div class="bar-track">
                <div class="bar-fill" :class="fillCls(s.cls)" :style="{ width: s.pct + '%' }"></div>
              </div>
            </div>
            <div v-if="kinds.length" class="divider"></div>
            <div v-if="kinds.length" class="chip-list">
              <span v-for="k in kinds" :key="k[0]" class="tag neutral">{{ KIND_LABEL[k[0]] || k[0] }} {{ k[1] }}</span>
            </div>
          </div>
        </div>
      </div>

      <div class="split">
        <div class="card tight">
          <div class="card-head">外部调用构成 <span class="hint">LLM / 向量化 / 精排</span></div>
          <div v-if="ov.external.by_type.length" class="table-scroll">
            <table class="table">
              <thead><tr><th>类型</th><th class="num">调用</th><th class="num">失败</th><th class="num">均耗时</th><th class="num">Token</th></tr></thead>
              <tbody>
                <tr v-for="t in ov.external.by_type" :key="t.type">
                  <td class="strong">{{ CALL_LABEL[t.type] || t.type }}</td>
                  <td class="num">{{ t.calls }}</td>
                  <td class="num" :class="{ 'err-text': t.errors }">{{ t.errors }}</td>
                  <td class="num">{{ fmtMs(t.avg_ms) }}</td>
                  <td class="num">{{ fmtInt(t.tokens) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <div v-else class="empty sm">窗口内没有外部调用</div>
        </div>

        <div class="card tight">
          <div class="card-head">模型维度 <span class="hint">按模型聚合调用量</span></div>
          <div v-if="ov.external.by_model.length" class="table-scroll">
            <table class="table">
              <thead><tr><th>模型</th><th class="num">调用</th><th class="num">均耗时</th><th class="num">Token</th></tr></thead>
              <tbody>
                <tr v-for="m in ov.external.by_model" :key="m.model">
                  <td class="strong mono small">{{ m.model }}</td>
                  <td class="num">{{ m.calls }}</td>
                  <td class="num">{{ fmtMs(m.avg_ms) }}</td>
                  <td class="num">{{ fmtInt(m.tokens) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <div v-else class="empty sm">窗口内没有模型调用</div>
        </div>
      </div>

      <div class="card tight">
        <div class="card-head">
          最近链路
          <router-link to="/obs/traces" class="hint">查看全部 →</router-link>
        </div>
        <div v-if="ov.recent.length" class="table-scroll">
          <table class="table">
            <caption class="sr-only">最近 8 条链路，点击行或按回车进入详情</caption>
            <thead>
              <tr>
                <th>链路</th><th>类型</th><th>问题</th><th>状态</th>
                <th class="num">轮次</th><th class="num">外部调用</th><th class="num">Token</th>
                <th class="num">耗时</th><th>开始时间</th>
              </tr>
            </thead>
            <tbody>
              <TraceRow v-for="t in ov.recent" :key="t.id" :t="t" @open="openTrace" />
            </tbody>
          </table>
        </div>
        <div v-else class="empty">
          还没有链路，去 <router-link to="/">问答页</router-link> 提一个问题
        </div>
      </div>
    </template>

    <div v-else class="card">
      <div class="empty">没有可显示的指标。换个时间范围或刷新重试。</div>
    </div>
  </template>
</template>

<style scoped>
/* 只补本页需要、而 comps.css / viz.css 里没有的三类：
   块间距、状态条的语义色、空柱高度。颜色一律走令牌（styles/ 是别人的写域，不动）。 */
.filter-row { margin-bottom: var(--sp-3); }
.health-card { margin-bottom: var(--sp-3); }
.health-verdict { gap: var(--sp-2); margin-bottom: var(--sp-3); }
.gate-foot { gap: var(--sp-2); }
/* 口径说明贴着脚注，但不再叠一层有底色的脚注条（两层脚注会读成两张卡） */
.gate-note {
  padding: var(--sp-2) 16px var(--sp-3);
  font-size: var(--fs-xs);
  color: var(--dim);
  line-height: 1.8;
  letter-spacing: 0.02em;
}
.stat-row { margin-bottom: var(--sp-4); }
.body-gap { margin-top: var(--sp-3); }
.sk-line { height: 14px; width: 34%; }
.sk-block { height: 52px; margin-top: var(--sp-3); }
.split + .split,
.split + .card { margin-top: var(--sp-3); }
/* 状态分布的条按语义着色：只是把 tag 的语义搬到条上，不新增颜色 */
.fill-bad { background: var(--bad); }
.fill-warn { background: var(--warn); }
/* 空桶不画 2px 底线，否则「零请求」和「一条请求」看起来一样 */
.spark-bar.zero { min-height: 0; }
</style>
