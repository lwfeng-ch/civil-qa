<script setup>
import { onMounted, onUnmounted, reactive, ref, computed } from 'vue'
import { useRouter } from 'vue-router'
import { monitor, statusMeta, fmtMs, fmtTime, shortId, KIND_LABEL, fmtInt } from '../api'

const router = useRouter()
const SIZE = 30

const filters = reactive({ kind: '', status: '', q: '', hours: 24 })
const rows = ref([])
const total = ref(0)
const page = ref(0)
const err = ref('')
const loading = ref(false)
const auto = ref(false)
let timer = null

const maxLatency = computed(() => Math.max(1, ...rows.value.map(r => r.latency_ms || 0)))

async function load() {
  loading.value = true
  err.value = ''
  try {
    const data = await monitor.traces({
      kind: filters.kind,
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

function open(id) {
  router.push(`/obs/traces/${id}`)
}

function toggleAuto() {
  auto.value = !auto.value
  if (timer) { clearInterval(timer); timer = null }
  if (auto.value) timer = setInterval(load, 5000)
}

onMounted(load)
onUnmounted(() => timer && clearInterval(timer))
</script>

<template>
  <div class="card" style="margin-bottom: 14px; padding: 14px 16px">
    <div class="row wrap">
      <select v-model="filters.kind" class="select" style="width: 132px" @change="apply">
        <option value="">全部类型</option>
        <option value="chat">多轮问答</option>
        <option value="qa">单次问答</option>
        <option value="eval">评测</option>
        <option value="external">外部调用</option>
      </select>
      <select v-model="filters.status" class="select" style="width: 132px" @change="apply">
        <option value="">全部状态</option>
        <option value="passed">通过</option>
        <option value="give_up">已拒答</option>
        <option value="degraded">门控降级</option>
        <option value="blocked">超范围</option>
        <option value="error">异常</option>
        <option value="running">进行中</option>
      </select>
      <select v-model.number="filters.hours" class="select" style="width: 116px" @change="apply">
        <option :value="1">近 1 小时</option>
        <option :value="6">近 6 小时</option>
        <option :value="24">近 24 小时</option>
        <option :value="168">近 7 天</option>
        <option :value="0">全部时间</option>
      </select>
      <input v-model="filters.q" class="input" style="flex: 1; min-width: 180px" placeholder="搜索链路 ID / 会话 / 问题" @keyup.enter="apply" />
      <button class="btn" @click="apply">查询</button>
      <button class="btn" :class="{ primary: auto }" @click="toggleAuto">{{ auto ? '自动刷新中' : '自动刷新' }}</button>
    </div>
  </div>

  <div class="card tight">
    <div class="card-head">
      调用链路
      <span class="hint">{{ total }} 条 · 第 {{ page + 1 }} 页</span>
    </div>
    <div v-if="err" class="empty">加载失败：{{ err }}</div>
    <div v-else-if="loading && !rows.length" class="empty">加载中…</div>
    <div v-else-if="!rows.length" class="empty">没有符合条件的链路</div>
    <div v-else class="table-scroll">
    <table class="table">
      <thead>
        <tr>
          <th>链路</th><th>类型</th><th>问题</th><th>状态</th>
          <th class="num">轮次</th><th class="num">外部调用</th><th class="num">Token</th>
          <th style="width: 140px">耗时</th><th>开始时间</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="r in rows" :key="r.id" style="cursor: pointer" @click="open(r.id)">
          <td class="mono" style="color: var(--info)">{{ shortId(r.id) }}</td>
          <td><span class="tag neutral">{{ KIND_LABEL[r.kind] || r.kind }}</span></td>
          <td class="strong" style="max-width: 380px">{{ r.question || '—' }}</td>
          <td><span class="tag" :class="statusMeta(r.status).cls">{{ statusMeta(r.status).text }}</span></td>
          <td class="num">{{ r.rounds }}</td>
          <td class="num">{{ r.external_calls }}</td>
          <td class="num">{{ fmtInt((r.tokens_in || 0) + (r.tokens_out || 0)) }}</td>
          <td>
            <div class="row" style="gap: 8px">
              <div class="bar-track" style="flex: 1"><div class="bar-fill" :style="{ width: ((r.latency_ms || 0) / maxLatency) * 100 + '%' }"></div></div>
              <span class="mono small dim" style="min-width: 56px; text-align: right">{{ fmtMs(r.latency_ms) }}</span>
            </div>
          </td>
          <td class="mono small dim nowrap">{{ fmtTime(r.started_at) }}</td>
        </tr>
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
