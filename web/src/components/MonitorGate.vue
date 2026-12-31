<script setup>
import { onMounted, onUnmounted, ref } from 'vue'
import { monitor } from '../api'
import { useAuth } from '../useAuth'

const emit = defineEmits(['ready'])
const auth = useAuth()
const state = ref('checking')
let alive = true

async function check() {
  state.value = 'checking'
  try {
    const status = await monitor.status()
    if (!alive) return
    state.value = status.enabled ? 'ready' : 'off'
    if (status.enabled) emit('ready')
  } catch {
    if (alive) state.value = 'error'
  }
}
onMounted(check)
onUnmounted(() => { alive = false })
</script>

<template>
  <slot v-if="state === 'ready'" />
  <div v-else-if="state === 'checking'" class="empty" role="status">正在检查记录状态…</div>
  <section v-else class="monitor-off" :role="state === 'error' ? 'alert' : 'status'">
    <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 12h4l3-8 4 16 3-8h4"/></svg>
    <h2>{{ state === 'off' ? '当前未开启运行记录' : '暂时无法读取运行状态' }}</h2>
    <p v-if="state === 'off'">开启运行记录后，这里会显示新的链路耗时和调用详情。</p>
    <p v-else>请检查服务连接后再试。</p>
    <div class="row wrap">
      <router-link v-if="state === 'off' && auth.has('admin.traces')" class="btn sm" to="/admin/traces">查看作答记录</router-link>
      <button type="button" class="btn sm primary" @click="check">重新检查</button>
    </div>
  </section>
</template>

<style scoped>
.monitor-off { display: grid; justify-items: center; text-align: center; gap: 14px; padding: clamp(40px, 12vh, 140px) 18px; }
.monitor-off svg { width: 58px; height: 58px; padding: 14px; border-radius: 20px; background: var(--accent-soft); stroke: var(--accent); fill: none; stroke-linecap: round; stroke-width: 1.7; }
.monitor-off h2 { font-size: 21px; font-weight: 560; }
.monitor-off p { color: var(--muted); line-height: 1.65; max-width: 34em; }
.monitor-off .row { justify-content: center; margin-top: 6px; }
</style>
