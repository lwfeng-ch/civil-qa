<script setup>
import { onMounted, ref, computed } from 'vue'
import { api, statusMeta, fmtPct, fmtInt, monitor } from '../api'

const stats = ref(null)
const sessions = ref([])
const quality = ref(null)
const cost = ref(null)
const usage = ref(null)
const err = ref('')
const loading = ref(true)

const parts = computed(() => {
  if (!stats.value) return []
  const entries = Object.entries(stats.value.by_part || {})
  const max = Math.max(1, ...entries.map(([, v]) => v))
  return entries.map(([name, count]) => ({ name, count, pct: (count / max) * 100 }))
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
  // 质量卡与主信息解耦：观测层没开时只显示占位，不阻塞页面
  try {
    const [q, c, u] = await Promise.all([monitor.quality(24), monitor.cost(24), api.usage()])
    quality.value = q
    cost.value = c
    usage.value = u
  } catch (e) { /* ignore */ }
})
</script>

<template>
  <div v-if="err" class="card"><div class="empty">加载失败：{{ err }}</div></div>
  <div v-else-if="loading" class="card"><div class="empty">加载中…</div></div>

  <template v-else>
    <div class="grid grid-4" style="margin-bottom: 14px">
      <div class="stat accent">
        <div class="label">条文总数</div>
        <div class="value">{{ stats.total }}</div>
        <div class="foot">{{ stats.meta.effective_date }} 施行 · 现行有效</div>
      </div>
      <div class="stat">
        <div class="label">编章覆盖</div>
        <div class="value">{{ parts.length }}</div>
        <div class="foot">{{ parts.map(p => p.name).filter(n => n !== '附则').length }} 编 + 附则</div>
      </div>
      <div class="stat">
        <div class="label">检索索引</div>
        <div class="value">{{ stats.index.bm25_size_kb }} KB</div>
        <div class="foot">BM25 + 条号通道 · DB {{ stats.index.db_size_kb }} KB</div>
      </div>
      <div class="stat">
        <div class="label">增强检索</div>
        <div class="value" style="font-size: 20px; padding-top: 4px">
          <span class="tag" :class="stats.index.vector_enabled ? 'ok' : 'neutral'">向量 {{ stats.index.vector_enabled ? '开' : '关' }}</span>
          <span class="tag" :class="stats.index.rerank_enabled ? 'ok' : 'neutral'" style="margin-left: 6px">精排 {{ stats.index.rerank_enabled ? '开' : '关' }}</span>
        </div>
        <div class="foot">可在参数配置中启用</div>
      </div>
    </div>

    <div class="card" style="margin-bottom: 14px">
      <div class="card-head">质量与成本 <span class="hint">近 24 小时 · 来自观测库</span></div>
      <div v-if="!quality" class="empty">加载中…</div>
      <div v-else-if="quality.available === false" class="empty">观测层未启用，启用后这里显示降级率、拒答率与延迟分位</div>
      <div v-else class="grid grid-4">
        <div class="stat">
          <div class="label">问答量</div>
          <div class="value">{{ fmtInt(quality.total) }}</div>
          <div class="foot">拒答 {{ fmtPct(quality.refusal_rate) }} · 错误 {{ fmtPct(quality.error_rate) }}</div>
        </div>
        <div class="stat">
          <div class="label">降级率</div>
          <div class="value">{{ fmtPct(quality.degrade_rate) }}</div>
          <div class="foot">重试率 {{ fmtPct(quality.retry_rate) }} · 均轮 {{ quality.avg_rounds }}</div>
        </div>
        <div class="stat">
          <div class="label">延迟 P50 / P95</div>
          <div class="value" style="font-size: 18px">{{ (quality.latency_ms.p50 / 1000).toFixed(1) }}s / {{ (quality.latency_ms.p95 / 1000).toFixed(1) }}s</div>
          <div class="foot">token {{ fmtInt(quality.tokens.in) }} 入 / {{ fmtInt(quality.tokens.out) }} 出</div>
        </div>
        <div class="stat">
          <div class="label">今日成本（估算）</div>
          <div class="value">{{ cost && cost.priced ? `¥${cost.total.toFixed(2)}` : '未计价' }}</div>
          <div class="foot">今日调用 {{ fmtInt(usage?.requests || 0) }} 次 · {{ fmtInt(usage?.tokens || 0) }} tokens</div>
        </div>
      </div>
    </div>

    <div class="split">
      <div class="card tight">
        <div class="card-head">编章分布 <span class="hint">按条数</span></div>
        <div class="card-body">
          <div v-for="p in parts" :key="p.name" style="margin-bottom: 13px">
            <div class="row" style="justify-content: space-between; margin-bottom: 4px">
              <span class="small" style="color: var(--text)">{{ p.name }}</span>
              <span class="small mono dim">{{ p.count }}</span>
            </div>
            <div class="bar-track"><div class="bar-fill" :style="{ width: p.pct + '%' }"></div></div>
          </div>
        </div>
      </div>

      <div class="card tight">
        <div class="card-head">运行环境</div>
        <div class="card-body">
          <div class="kv">
            <span class="k">模型端点</span><span class="v">{{ stats.provider.provider }}</span>
            <span class="k">模型</span><span class="v mono">{{ stats.provider.model }}</span>
            <span class="k">索引目录</span><span class="v mono">{{ stats.index.dir }}</span>
            <span class="k">时效状态</span>
            <span class="v">{{ Object.entries(stats.by_status).map(([k, v]) => `${k} ${v}`).join(' · ') }}</span>
            <span class="k">最长条文</span>
            <span class="v small">{{ stats.longest.map(x => `${x.id.replace('《民法典》#', '')}（${x.char_len}字）`).join('，') }}</span>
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

    <div class="card tight" style="margin-top: 14px">
      <div class="card-head">最近运行 <span class="hint">取自 logs/traces.jsonl</span></div>
      <div v-if="!sessions.length" class="empty">还没有运行记录，去问答测试台跑一次</div>
      <table v-else class="table">
        <thead>
          <tr><th>会话</th><th>问题</th><th>状态</th><th class="num">轮次</th><th class="num">事件</th></tr>
        </thead>
        <tbody>
          <tr v-for="s in sessions" :key="s.session">
            <td class="mono dim">{{ s.session }}</td>
            <td class="strong">{{ s.question || '—' }}</td>
            <td><span class="tag" :class="statusMeta(s.status).cls">{{ statusMeta(s.status).text }}</span></td>
            <td class="num">{{ s.rounds }}</td>
            <td class="num">{{ s.events }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </template>
</template>
