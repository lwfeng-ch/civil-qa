<script setup>
import { onMounted, ref, computed } from 'vue'
import { useRoute } from 'vue-router'
import { api } from './api'

const route = useRoute()
const health = ref(null)
const isUser = computed(() => route.meta.layout === 'user')

const nav = [
  { path: '/admin/dashboard', label: '概览' },
  { path: '/admin/bench', label: '问答测试台' },
  { path: '/admin/retrieval', label: '检索调试' },
  { path: '/admin/corpus', label: '语料浏览' },
  { path: '/admin/eval', label: '评测集' },
  { path: '/admin/traces', label: '运行轨迹' },
  { path: '/admin/settings', label: '参数配置' }
]

const title = computed(() => route.meta.title || '')
const sub = computed(() => route.meta.sub || '')

onMounted(async () => {
  try { health.value = await api.health() } catch (e) { health.value = { ok: false } }
})
</script>

<template>
  <router-view v-if="isUser" />

  <div v-else class="app">
    <aside class="side">
      <div class="brand">
        <h1>民法典智能问答</h1>
        <div class="sub">ADMIN CONSOLE</div>
      </div>
      <nav class="nav">
        <router-link v-for="n in nav" :key="n.path" :to="n.path" active-class="active">
          <span class="dot"></span>{{ n.label }}
        </router-link>
      </nav>
      <div class="side-foot">
        <div>
          <span class="live" :style="{ background: health?.ok ? 'var(--ok)' : 'var(--bad)' }"></span>
          {{ health?.ok ? '服务运行中' : '服务未连接' }}
        </div>
        <div v-if="health">{{ health.articles }} 条 · {{ health.provider }}</div>
        <div style="margin-top: 8px"><router-link to="/" style="color: var(--muted)">← 返回问答页</router-link></div>
      </div>
    </aside>

    <main class="main">
      <div class="page-head">
        <div>
          <h2>{{ title }}</h2>
          <div class="desc">{{ sub }}</div>
        </div>
        <div class="page-actions"><slot name="actions"></slot></div>
      </div>
      <router-view />
    </main>
  </div>
</template>
