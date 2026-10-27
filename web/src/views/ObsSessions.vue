<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { monitor, statusMeta, fmtMs, fmtTime, shortId, fmtInt, renderAnswer } from '../api'

const route = useRoute()
const list = ref([])
const keyword = ref('')
const current = ref('')
const detail = ref(null)
const err = ref('')
const loading = ref(false)
const detailLoading = ref(false)

const filtered = computed(() => {
  const k = keyword.value.trim().toLowerCase()
  if (!k) return list.value
  return list.value.filter(s => (s.title || '').toLowerCase().includes(k) || s.id.includes(k))
})

async function loadList() {
  loading.value = true
  try {
    const d = await monitor.sessions({ limit: 100 })
    list.value = d.items || []
    const wanted = route.query.session
    if (wanted) await open(String(wanted))
    else if (list.value.length) await open(list.value[0].id)
  } catch (e) {
    err.value = e.message
  } finally {
    loading.value = false
  }
}

async function open(sid) {
  current.value = sid
  detailLoading.value = true
  try {
    detail.value = await monitor.session(sid)
  } catch (e) {
    detail.value = null
    err.value = e.message
  } finally {
    detailLoading.value = false
  }
}

function metaOf(m) {
  return m.meta || {}
}

watch(() => route.query.session, (v) => { if (v) open(String(v)) })

onMounted(loadList)
</script>

<template>
  <div v-if="err" class="card" style="margin-bottom: 14px"><div class="empty">{{ err }}</div></div>

  <div class="split" style="grid-template-columns: 330px minmax(0, 1fr)">
    <div class="card tight">
      <div class="card-head">会话 <span class="hint">{{ filtered.length }}</span></div>
      <div style="padding: 10px 12px">
        <input v-model="keyword" class="input" placeholder="搜索标题或会话号" />
      </div>
      <div style="max-height: 640px; overflow: auto">
        <div v-if="loading && !list.length" class="empty">加载中…</div>
        <div v-else-if="!filtered.length" class="empty">还没有会话</div>
        <div
          v-for="s in filtered"
          :key="s.id"
          style="padding: 10px 14px; border-top: 1px solid var(--line-soft); cursor: pointer"
          :style="current === s.id ? 'background: var(--accent-soft)' : ''"
          @click="open(s.id)"
        >
          <div class="row" style="justify-content: space-between; gap: 8px">
            <span class="mono small dim">{{ s.id }}</span>
            <span v-if="s.last_status" class="tag" :class="statusMeta(s.last_status).cls">{{ statusMeta(s.last_status).text }}</span>
          </div>
          <div class="small" style="color: var(--text); margin-top: 3px">{{ s.title || '（未命名）' }}</div>
          <div class="small dim">
            {{ s.n }} 条消息 · {{ s.traces || 0 }} 链路 · {{ fmtTime(s.updated_at) }}
          </div>
        </div>
      </div>
    </div>

    <div class="card tight">
      <div class="card-head">
        问答记录
        <span class="hint" v-if="detail">{{ detail.session_id }} · {{ detail.stats.messages }} 条消息</span>
      </div>
      <div v-if="detailLoading" class="empty">加载中…</div>
      <div v-else-if="!detail" class="empty">选择左侧会话</div>
      <div v-else class="card-body">
        <div class="grid grid-3" style="margin-bottom: 16px">
          <div class="stat" style="padding: 12px 14px">
            <div class="label">链路数</div>
            <div class="value" style="font-size: 20px">{{ detail.stats.traces }}</div>
            <div class="foot">累计 {{ fmtMs(detail.stats.latency_ms) }}</div>
          </div>
          <div class="stat" style="padding: 12px 14px">
            <div class="label">Token 输入</div>
            <div class="value" style="font-size: 20px">{{ fmtInt(detail.stats.tokens_in) }}</div>
            <div class="foot">来自接口 usage</div>
          </div>
          <div class="stat" style="padding: 12px 14px">
            <div class="label">Token 输出</div>
            <div class="value" style="font-size: 20px">{{ fmtInt(detail.stats.tokens_out) }}</div>
            <div class="foot">来自接口 usage</div>
          </div>
        </div>

        <div v-if="!detail.messages.length" class="empty">该会话没有消息</div>
        <div v-for="(m, i) in detail.messages" :key="i" class="bubble" :class="m.role">
          <div class="bubble-head">
            <span class="tag" :class="m.role === 'user' ? 'info' : 'accent'">{{ m.role === 'user' ? '用户' : '助手' }}</span>
            <span class="small dim mono">{{ fmtTime(m.created_at) }}</span>
            <span v-if="metaOf(m).status" class="tag" :class="statusMeta(metaOf(m).status).cls">{{ statusMeta(metaOf(m).status).text }}</span>
            <span v-if="metaOf(m).rounds" class="small dim">{{ metaOf(m).rounds }} 轮</span>
            <span v-if="metaOf(m).tokens" class="small dim">{{ metaOf(m).tokens }} token</span>
            <div class="spacer"></div>
            <router-link v-if="metaOf(m).trace_id" :to="`/obs/traces/${metaOf(m).trace_id}`" class="small mono">查看链路 →</router-link>
          </div>
          <div class="bubble-body rich" v-html="renderAnswer(m.content)"></div>
          <div v-if="m.citations && m.citations.length" class="chip-list" style="margin-top: 8px">
            <span v-for="c in m.citations" :key="c.article_id" class="chip" :title="c.snippet">{{ c.article_id }}</span>
          </div>
        </div>

        <div class="divider"></div>
        <div class="card-head" style="padding: 0 0 10px; border: 0">本会话链路</div>
        <table class="table" v-if="detail.traces.length">
          <thead><tr><th>链路</th><th>状态</th><th class="num">轮次</th><th class="num">调用</th><th class="num">耗时</th><th>时间</th></tr></thead>
          <tbody>
            <tr v-for="t in detail.traces" :key="t.id">
              <td><router-link :to="`/obs/traces/${t.id}`" class="mono">{{ shortId(t.id) }}</router-link></td>
              <td><span class="tag" :class="statusMeta(t.status).cls">{{ statusMeta(t.status).text }}</span></td>
              <td class="num">{{ t.rounds }}</td>
              <td class="num">{{ t.external_calls }}</td>
              <td class="num">{{ fmtMs(t.latency_ms) }}</td>
              <td class="mono small dim">{{ fmtTime(t.started_at) }}</td>
            </tr>
          </tbody>
        </table>
        <div v-else class="empty">该会话暂无观测链路（可能产生于监控平台启用之前）</div>
      </div>
    </div>
  </div>
</template>
