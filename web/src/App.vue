<script setup>
import { onMounted, ref, computed } from 'vue'
import { useRoute } from 'vue-router'
import { api } from './api'

const route = useRoute()
const health = ref(null)
// blank（登录页）与 user（问答页）都脱离后台侧栏骨架，只渲染 router-view
const bare = computed(() => ['user', 'blank'].includes(route.meta.layout))

// 导航按「问句质量」与「运行观测」分成两段：前者回答系统答得对不对，
// 后者回答系统跑得好不好。编号 §01–§11 是全站骨架的记忆点。
const nav = [
  {
    group: 'QUALITY',
    label: '问答与质量',
    items: [
      { path: '/admin/dashboard', label: '概览' },
      { path: '/admin/bench', label: '问答测试台' },
      { path: '/admin/retrieval', label: '检索调试' },
      { path: '/admin/corpus', label: '语料浏览' },
      { path: '/admin/eval', label: '评测集' },
      { path: '/admin/traces', label: '运行轨迹' },
      { path: '/admin/settings', label: '参数配置' },
      { path: '/admin/models', label: '模型与 API' }
    ]
  },
  {
    group: 'OBSERVABILITY',
    label: '监控平台',
    items: [
      { path: '/obs/overview', label: '指标看板' },
      { path: '/obs/traces', label: '调用链路' },
      { path: '/obs/sessions', label: '会话记录' },
      { path: '/obs/calls', label: '外部调用' }
    ]
  }
]

const flatNav = computed(() => nav.flatMap(g => g.items.map(it => ({ ...it, group: g.label }))))

const current = computed(() => {
  const exact = flatNav.value.findIndex(n => n.path === route.path)
  if (exact >= 0) return flatNav.value[exact]
  // 详情页（/obs/traces/:id）归到父级导航项，编号连续不断档
  const parent = flatNav.value.find(n => route.path.startsWith(n.path + '/'))
  return parent || null
})

const overline = computed(() => {
  const idx = current.value ? flatNav.value.indexOf(current.value) + 1 : 0
  const code = idx ? `§ ${String(idx).padStart(2, '0')}` : '§ —'
  return `${code} · ${current.value?.group || 'CONSOLE'}`
})

const title = computed(() => route.meta.title || '')
const sub = computed(() => route.meta.sub || '')

onMounted(async () => {
  try { health.value = await api.health() } catch (e) { health.value = { ok: false } }
})

async function logout() {
  try { await api.auth.logout() } catch (e) { /* ignore */ }
  location.href = '/admin/login'
}
</script>

<template>
  <router-view v-if="bare" />

  <div v-else class="app">
    <aside class="side">
      <div class="brand">
        <div class="brand-row">
          <span class="seal" aria-hidden="true">典</span>
          <div>
            <h1>民法典智能问答</h1>
            <div class="sub">CIVIL CODE CONSOLE</div>
          </div>
        </div>
      </div>
      <nav class="nav">
        <template v-for="g in nav" :key="g.group">
          <div class="nav-group">{{ g.group }} · {{ g.label }}</div>
          <router-link v-for="n in g.items" :key="n.path" :to="n.path" active-class="active">
            <span class="dot"></span>{{ n.label }}
          </router-link>
        </template>
      </nav>
      <div class="side-foot">
        <div>
          <span class="live" :style="{ background: health?.ok ? 'var(--ok)' : 'var(--bad)' }"></span>
          {{ health?.ok ? '服务运行中' : '服务未连接' }}
        </div>
        <div v-if="health">{{ health.articles }} 条 · {{ health.provider }}</div>
        <div><router-link to="/">← 返回问答页</router-link></div>
        <div style="margin-top: 8px">
          <a href="#" @click.prevent="logout">退出登录</a>
        </div>
      </div>
    </aside>

    <main class="main">
      <header class="page-head">
        <div>
          <div class="ph-overline">{{ overline }}</div>
          <h2>{{ title }}</h2>
          <div class="desc">{{ sub }}</div>
        </div>
        <div class="page-actions"><slot name="actions"></slot></div>
      </header>
      <router-view />
    </main>
  </div>
</template>
