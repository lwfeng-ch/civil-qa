<script setup>
import { onMounted, ref, computed } from 'vue'
import { monitor, statusMeta, fmtMs, fmtInt, fmtTime, shortId, KIND_LABEL, CALL_LABEL } from '../api'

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

const peak = computed(() => Math.max(1, ...series.value.map(b => b.traces)))

const statusRows = computed(() => {
  const dist = ov.value?.traces?.by_status || {}
  const max = Math.max(1, ...Object.values(dist))
  return Object.entries(dist)
    .sort((a, b) => b[1] - a[1])
    .map(([k, v]) => ({ key: k, count: v, pct: (v / max) * 100, ...statusMeta(k) }))
})

const gates = computed(() => Object.entries(ov.value?.quality?.gates || {}))

const kinds = computed(() => Object.entries(ov.value?.traces?.by_kind || {}))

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

onMounted(load)
</script>

<template>
  <div v-if="err" class="card"><div class="empty">加载失败：{{ err }}</div></div>
  <div v-else-if="loading" class="card"><div class="empty">加载中…</div></div>

  <template v-else>
    <div class="card" v-if="st && !st.enabled" style="border-color: rgba(211,164,78,.35)">
      <div class="card-head" style="padding: 0 0 10px; border: 0">观测层未启用</div>
      <div class="small muted">{{ st.hint }}</div>
    </div>

    <template v-else>
      <div class="row wrap" style="margin-bottom: 14px">
        <div class="seg">
          <button v-for="r in RANGES" :key="r.v" :class="{ on: range === r.v }" @click="setRange(r.v)">{{ r.label }}</button>
        </div>
        <div class="spacer"></div>
        <span class="small dim mono" v-if="st">{{ st.counts.obs_traces }} 链路 · {{ st.counts.obs_spans }} span · {{ st.size_kb }} KB</span>
        <button class="btn sm" @click="load">刷新</button>
      </div>

      <div class="grid grid-4" style="margin-bottom: 14px">
        <div class="stat accent">
          <div class="label">请求总数</div>
          <div class="value">{{ fmtInt(ov.traces.total) }}</div>
          <div class="foot">
            通过 {{ ov.traces.passed }} · 失败 {{ ov.traces.failed }}
            <span v-if="ov.traces.running"> · 进行中 {{ ov.traces.running }}</span>
          </div>
        </div>
        <div class="stat">
          <div class="label">通过率</div>
          <div class="value">{{ (ov.quality.pass_rate * 100).toFixed(1) }}%</div>
          <div class="foot">按已结束链路计 · 会话 {{ ov.traces.sessions }}</div>
        </div>
        <div class="stat">
          <div class="label">P95 延迟</div>
          <div class="value">{{ fmtMs(ov.latency.p95) }}</div>
          <div class="foot">均值 {{ fmtMs(ov.latency.avg) }} · 最高 {{ fmtMs(ov.latency.max) }}</div>
        </div>
        <div class="stat">
          <div class="label">外部接口调用</div>
          <div class="value">{{ fmtInt(ov.external.total) }}</div>
          <div class="foot">失败 {{ ov.external.errors }} · 错误率 {{ (ov.external.error_rate * 100).toFixed(1) }}%</div>
        </div>
      </div>

      <div class="split" style="margin-bottom: 14px">
        <div class="card tight">
          <div class="card-head">请求趋势 <span class="hint">按小时分桶 · 红段为失败</span></div>
          <div class="card-body">
            <div class="spark">
              <div v-for="(b, i) in series" :key="i" class="spark-col" :title="`${b.label} 请求 ${b.traces} · 失败 ${b.failed} · 均耗时 ${b.avg_ms}ms`">
                <div class="spark-bar" :style="{ height: (b.traces / peak) * 100 + '%', minHeight: b.traces ? '2px' : '0px' }">
                  <div class="spark-fail" :style="{ height: b.traces ? (b.failed / b.traces) * 100 + '%' : '0%' }"></div>
                </div>
                <div class="spark-x">{{ i % 4 === 0 ? b.label : '' }}</div>
              </div>
            </div>
            <div class="divider"></div>
            <div class="grid grid-3">
              <div>
                <div class="small dim">Token 输入</div>
                <div class="mono" style="font-size: 15px">{{ fmtInt(ov.tokens.in) }}</div>
              </div>
              <div>
                <div class="small dim">Token 输出</div>
                <div class="mono" style="font-size: 15px">{{ fmtInt(ov.tokens.out) }}</div>
              </div>
              <div>
                <div class="small dim">编排估算</div>
                <div class="mono" style="font-size: 15px">{{ fmtInt(ov.tokens.estimated) }}</div>
              </div>
            </div>
          </div>
        </div>

        <div class="card tight">
          <div class="card-head">状态分布 <span class="hint">{{ range }} 小时内</span></div>
          <div class="card-body">
            <div v-if="!statusRows.length" class="empty">窗口内还没有链路</div>
            <div v-for="s in statusRows" :key="s.key" style="margin-bottom: 12px">
              <div class="row" style="justify-content: space-between; margin-bottom: 4px">
                <span class="tag" :class="s.cls">{{ s.text }}</span>
                <span class="small mono dim">{{ s.count }}</span>
              </div>
              <div class="bar-track">
                <div class="bar-fill" :style="{ width: s.pct + '%', background: s.cls === 'bad' ? 'var(--bad)' : s.cls === 'warn' ? 'var(--warn)' : 'var(--accent)' }"></div>
              </div>
            </div>
            <div v-if="gates.length" class="divider"></div>
            <div v-if="gates.length" class="chip-list">
              <span v-for="g in gates" :key="g[0]" class="tag warn">门控 {{ g[0] }} × {{ g[1] }}</span>
            </div>
            <div v-if="kinds.length" class="chip-list" style="margin-top: 10px">
              <span v-for="k in kinds" :key="k[0]" class="tag neutral">{{ KIND_LABEL[k[0]] || k[0] }} {{ k[1] }}</span>
            </div>
          </div>
        </div>
      </div>

      <div class="split" style="margin-bottom: 14px">
        <div class="card tight">
          <div class="card-head">外部调用构成 <span class="hint">LLM / 向量化 / 精排</span></div>
          <table class="table" v-if="ov.external.by_type.length">
            <thead><tr><th>类型</th><th class="num">调用</th><th class="num">失败</th><th class="num">均耗时</th><th class="num">Token</th></tr></thead>
            <tbody>
              <tr v-for="t in ov.external.by_type" :key="t.type">
                <td class="strong">{{ CALL_LABEL[t.type] || t.type }}</td>
                <td class="num">{{ t.calls }}</td>
                <td class="num" :style="t.errors ? 'color: var(--bad)' : ''">{{ t.errors }}</td>
                <td class="num">{{ fmtMs(t.avg_ms) }}</td>
                <td class="num">{{ fmtInt(t.tokens) }}</td>
              </tr>
            </tbody>
          </table>
          <div v-else class="empty">窗口内没有外部调用</div>
        </div>

        <div class="card tight">
          <div class="card-head">模型维度 <span class="hint">按模型聚合调用量</span></div>
          <table class="table" v-if="ov.external.by_model.length">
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
          <div v-else class="empty">窗口内没有模型调用</div>
        </div>
      </div>

      <div class="card tight">
        <div class="card-head">
          最近链路
          <router-link to="/obs/traces" class="hint" style="color: var(--info)">查看全部 →</router-link>
        </div>
        <table class="table" v-if="ov.recent.length">
          <thead>
            <tr><th>链路</th><th>类型</th><th>问题</th><th>状态</th><th class="num">轮次</th><th class="num">调用</th><th class="num">耗时</th><th>时间</th></tr>
          </thead>
          <tbody>
            <tr v-for="t in ov.recent" :key="t.id">
              <td><router-link :to="`/obs/traces/${t.id}`" class="mono">{{ shortId(t.id) }}</router-link></td>
              <td><span class="tag neutral">{{ KIND_LABEL[t.kind] || t.kind }}</span></td>
              <td class="strong">{{ t.question || '—' }}</td>
              <td><span class="tag" :class="statusMeta(t.status).cls">{{ statusMeta(t.status).text }}</span></td>
              <td class="num">{{ t.rounds }}</td>
              <td class="num">{{ t.external_calls }}</td>
              <td class="num">{{ fmtMs(t.latency_ms) }}</td>
              <td class="mono small dim">{{ fmtTime(t.started_at) }}</td>
            </tr>
          </tbody>
        </table>
        <div v-else class="empty">还没有链路，去 <router-link to="/">问答页</router-link> 提一个问题</div>
      </div>
    </template>
  </template>
</template>
