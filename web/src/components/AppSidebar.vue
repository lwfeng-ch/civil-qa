<script setup>
import { useRoute } from 'vue-router'
import CivilMark from './CivilMark.vue'

defineProps({
  health: { type: Object, default: null },
  menus: { type: Array, default: () => [] }
})
const emit = defineEmits(['navigate', 'close'])
const route = useRoute()

// 图形只修饰已授权的菜单项，路径、文案及顺序由服务端决定。
const icons = {
  '/admin/dashboard': 'M3 4h7v9H3zM14 4h7v5h-7zM3 17h7v3H3zM14 13h7v7h-7z',
  '/admin/bench': 'M5 4h14q2 0 2 2v9q0 2-2 2H9l-6 4V6q0-2 2-2ZM8 9h8M8 13h5',
  '/admin/retrieval': 'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5 6 6',
  '/admin/corpus': 'M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14',
  '/admin/feedback': 'M6 3h12q2 0 2 2v14q0 2-2 2H6q-2 0-2-2V5q0-2 2-2ZM8 8h8m-8 6 2 2 5-5',
  '/admin/eval': 'M4 20h16M6 15v-4m6 4V4m6 11V8',
  '/admin/traces': 'M3 11a9 9 0 1 1 2 7M3 5v6h6m3-4v6l3 2',
  '/admin/settings': 'M4 6h4m4 0h8M4 18h8m4 0h4M12 6a2 2 0 1 1-4 0 2 2 0 1 1 4 0ZM16 18a2 2 0 1 1-4 0 2 2 0 1 1 4 0Z',
  '/admin/models': 'M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3',
  '/obs/overview': 'M2 12h5l3-8 4 16 3-8h5',
  '/obs/traces': 'M4 6h16M4 12h11M4 18h6m6-2 2 2 4-5',
  '/obs/sessions': 'M3 4h14v10H8l-5 4ZM10 18h6l5 3V8',
  '/obs/calls': 'M8 4 3 9l5 5m-5-5h14m-1 1 5 5-5 5m5-5H7',
  '/admin/users': 'M14 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM3 20a7 6 0 0 1 14 0M17 5q5 3 0 6m1 4q3 1 3 5',
  '/admin/roles': 'M12 2 4 5v6q0 7 8 11 8-4 8-11V5ZM8 12l3 3 5-6',
  '/admin/audit': 'M12 21H5V3h10l4 4v4M8 8h4m-4 4h3m8 4a3 3 0 1 1-6 0 3 3 0 1 1 6 0Zm-1 2 3 3'
}
</script>

<template>
  <div class="drawer-brand">
    <CivilMark />民法典智能问答
    <button class="tool-icon nav-close" data-close-nav aria-label="关闭导航" @click="emit('close')">
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18"/></svg>
    </button>
  </div>
  <router-link to="/" class="side-new" title="前往问答" aria-label="前往问答" @click="emit('navigate')">
    <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m15 5 4 4m-1-7 4 4-14 14-5 1 1-5z"/></svg>
    <span>前往问答</span>
  </router-link>
  <nav class="nav" aria-label="控制台导航">
    <section v-for="g in menus" :key="g.group" :aria-label="g.group">
      <h2>{{ g.group }}</h2>
      <router-link v-for="n in g.items" :key="n.path" :to="n.path"
        :title="n.label" :aria-label="n.label" active-class="active"
        :class="{ active: route.path.startsWith(n.path + '/') }" @click="emit('navigate')">
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path :d="icons[n.path] || 'M4 4h16v16H4zM8 9h8m-8 5h6'"/>
        </svg>
        <span>{{ n.label }}</span>
        <span v-if="n.flag" class="nav-flag">{{ n.flag }}</span>
      </router-link>
    </section>
    <router-link v-if="!menus.length || route.path === '/account'" to="/account" active-class="active"
      title="我的账号" aria-label="我的账号" @click="emit('navigate')">
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM5 20a7 6 0 0 1 14 0"/></svg>
      <span>我的账号</span>
    </router-link>
  </nav>
  <div class="side-foot" role="status">
    <span class="live" :class="{ off: health && !health.ok, pending: !health }" aria-hidden="true"></span>
    <span>{{ health ? (health.ok ? '服务运行中' : '服务未连接') : '正在检查服务' }}</span>
    <span v-if="health?.provider" class="provider">{{ health.provider === 'fake' ? '本地演示' : health.provider }}</span>
  </div>
</template>
