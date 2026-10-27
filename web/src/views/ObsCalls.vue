<script setup>
import { onMounted, reactive, ref } from 'vue'
import { monitor, fmtMs, fmtTime, fmtInt } from '../api'

const SIZE = 30
const filters = reactive({ type: '', status: '', q: '', hours: 24 })
const rows = ref([])
const total = ref(0)
const page = ref(0)
const err = ref('')
const loading = ref(false)
const expanded = ref('')
const cache = reactive({})

// 列宽有限：类型用短标签，模型与端点压进同一行，全文放 title，
// 保证 1280 宽度下不横向溢出（表格仍保留 table-scroll 兜底）。
const CALL_SHORT = { generation: 'LLM', embedding: '向量', rerank: '精排' }

function shortModel(m) {
  return String(m || '').split('/').pop() || '—'
}

function shortHost(u) {
  const s = String(u || '').replace(/^https?:\/\//, '')
  return s.length > 46 ? `${s.slice(0, 32)}…${s.slice(-10)}` : s
}

async function load() {
  loading.value = true
  err.value = ''
  try {
    const data = await monitor.calls({
      type: filters.type,
      status: filters.status,
      q: filters.q,
      hours: filters.hours,
      limit: SIZE,
      offset: page.value * SIZE
    })
    rows.value = data.items || []
    total.value = data.total || 0
  } catch (e) {
    err.value = e.message
  } finally {
    loading.value = false
  }
}

function apply() {
  page.value = 0
  load()
}

function go(delta) {
  const next = page.value + delta
  if (next < 0 || next * SIZE >= total.value) return
  page.value = next
  load()
}

async function toggle(row) {
  if (expanded.value === row.id) {
    expanded.value = ''
    return
  }
  expanded.value = row.id
  if (!cache[row.id]) {
    try {
      cache[row.id] = await monitor.call(row.id)
    } catch (e) {
      cache[row.id] = { error: e.message }
    }
  }
}

function pretty(v) {
  if (v === null || v === undefined) return '—'
  if (typeof v === 'string') {
    try { return JSON.stringify(JSON.parse(v), null, 2) } catch (e) { return v }
  }
  return JSON.stringify(v, null, 2)
}

onMounted(load)
</script>

<template>
  <div class="card" style="margin-bottom: 14px; padding: 14px 16px">
    <div class="row wrap">
      <select v-model="filters.type" class="select" style="width: 128px" @change="apply">
        <option value="">全部类型</option>
        <option value="generation">LLM 生成</option>
        <option value="embedding">向量化</option>
        <option value="rerank">精排</option>
      </select>
      <select v-model="filters.status" class="select" style="width: 116px" @change="apply">
        <option value="">全部状态</option>
        <option value="ok">成功</option>
        <option value="error">失败</option>
      </select>
      <select v-model.number="filters.hours" class="select" style="width: 118px" @change="apply">
        <option :value="1">近 1 小时</option>
        <option :value="24">近 24 小时</option>
        <option :value="168">近 7 天</option>
        <option :value="0">全部时间</option>
      </select>
      <input v-model="filters.q" class="input" style="flex: 1; min-width: 170px" placeholder="搜索模型 / 端点 / 链路 ID" @keyup.enter="apply" />
      <button class="btn" @click="apply">查询</button>
    </div>
  </div>

  <div class="card tight">
    <div class="card-head">
      外部接口调用记录
      <span class="hint">{{ total }} 条 · 点击行查看完整输入输出</span>
    </div>
    <div v-if="err" class="empty">加载失败：{{ err }}</div>
    <div v-else-if="loading && !rows.length" class="empty">加载中…</div>
    <div v-else-if="!rows.length" class="empty">窗口内没有外部调用</div>
    <div v-else class="table-scroll">
      <table class="table calls-table">
        <thead>
          <tr>
            <th style="width: 18px"></th>
            <th style="width: 58px">类型</th>
            <th>调用 / 模型</th>
            <th class="num" style="width: 58px">状态</th>
            <th class="num" style="width: 84px">耗时</th>
            <th class="num" style="width: 104px">Token 入/出</th>
            <th class="num" style="width: 112px">时间</th>
          </tr>
        </thead>
        <tbody>
          <template v-for="r in rows" :key="r.id">
            <tr style="cursor: pointer" @click="toggle(r)">
              <td class="dim">{{ expanded === r.id ? '▾' : '▸' }}</td>
              <td><span class="tag" :class="r.type === 'generation' ? 'accent' : 'neutral'">{{ CALL_SHORT[r.type] || r.type }}</span></td>
              <td>
                <div class="strong mono small nowrap">{{ r.name }}</div>
                <div class="small dim clip" :title="`${r.model} · ${r.endpoint}`">
                  {{ shortModel(r.model) }} · {{ shortHost(r.endpoint) }}
                </div>
              </td>
              <td class="num">
                <span class="tag" :class="r.status === 'ok' ? 'ok' : 'bad'">{{ r.status_code || '—' }}</span>
              </td>
              <td class="num nowrap">{{ fmtMs(r.latency_ms) }}</td>
              <td class="num mono small nowrap">{{ fmtInt(r.input_tokens) }} / {{ fmtInt(r.output_tokens) }}</td>
              <td class="num mono small dim nowrap">{{ fmtTime(r.started_at) }}</td>
            </tr>
            <tr v-if="expanded === r.id">
              <td colspan="7" style="background: #0f1210">
                <div class="row wrap" style="padding: 10px 4px 8px; gap: 14px">
                  <span class="small dim">链路</span>
                  <router-link :to="`/obs/traces/${r.trace_id}`" class="mono small">{{ r.trace_id }}</router-link>
                  <span class="small dim">模型</span>
                  <span class="mono small">{{ r.model || '—' }}</span>
                  <span class="small dim">体积</span>
                  <span class="mono small">{{ fmtInt(r.request_chars) }} → {{ fmtInt(r.response_chars) }} 字符</span>
                  <span v-if="r.truncated" class="tag warn">已截断</span>
                </div>
                <div v-if="!cache[r.id]" class="empty">加载中…</div>
                <div v-else-if="cache[r.id].error" class="empty">{{ cache[r.id].error }}</div>
                <div v-else class="grid grid-2" style="padding: 0 0 8px">
                  <div>
                    <div class="small dim" style="margin-bottom: 6px">请求输入</div>
                    <pre class="pre" style="max-height: 420px">{{ pretty(cache[r.id].request) }}</pre>
                  </div>
                  <div>
                    <div class="small dim" style="margin-bottom: 6px">响应输出</div>
                    <pre class="pre" style="max-height: 420px">{{ pretty(cache[r.id].response) }}</pre>
                  </div>
                </div>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>
    <div class="pager" v-if="total > SIZE">
      <button class="btn sm" :disabled="page === 0" @click="go(-1)">上一页</button>
      <span>{{ page * SIZE + 1 }}–{{ Math.min((page + 1) * SIZE, total) }} / {{ total }}</span>
      <button class="btn sm" :disabled="(page + 1) * SIZE >= total" @click="go(1)">下一页</button>
    </div>
  </div>
</template>
