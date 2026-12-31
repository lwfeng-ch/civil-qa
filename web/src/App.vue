<script setup>
import { computed, nextTick, onMounted, onUnmounted, provide, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api, roleLabel } from './api'
import AppSidebar from './components/AppSidebar.vue'
import CivilMark from './components/CivilMark.vue'
import { cycleTheme, theme } from './useTheme'
import { useAuth } from './useAuth'

const route = useRoute()
const router = useRouter()
const auth = useAuth()
// 问题草稿只在这两个工具之间传递，不进入网址、本地存储或浏览器历史。
const debugSession = shallowRef(null)
provide('adminDebugSession', debugSession)
watch([() => route.path, auth.user], ([path, user], [, previous]) => {
  if (user !== previous || !['/admin/bench', '/admin/retrieval'].includes(path)) debugSession.value = null
})
const bare = computed(() => !route.matched.length || ['user', 'blank'].includes(route.meta.layout))
const title = computed(() => route.meta.title || '')
const name = computed(() => auth.user.value?.display_name || auth.user.value?.username || '我的账号')
const themeLabel = computed(() => theme.value === 'light' ? '切换深色模式' : '切换浅色模式')
const health = ref(null)
const navOpen = ref(false)
const navEl = ref(null)
const toggleEl = ref(null)
const compactQuery = window.matchMedia('(max-width: 960px)')
const compactNav = ref(compactQuery.matches)
const collapsed = ref(false)
const mainEl = ref(null)
const accountOpen = ref(false)
const accountEl = ref(null)
const accountButton = ref(null)

function syncWidth(event) {
  compactNav.value = event.matches
  navOpen.value = false
}

// 搜索和侧栏同用服务器菜单。没有权限的路径不参加匹配，也不发送搜索词。
const pages = computed(() => [
  ...auth.menus.value.flatMap(g => g.items.map(item => ({ ...item, group: g.group }))),
  { path: '/account', label: '我的账号', group: '个人' },
  { path: '/', label: '民事咨询', group: '问答' }
])
const currentParent = computed(() => pages.value.find(item => route.path.startsWith(item.path + '/')))
const searchEl = ref(null)
const searchInput = ref(null)
const searchOpen = ref(false)
const query = ref('')
const selected = ref(0)
const results = computed(() => {
  const q = query.value.trim().toLowerCase()
  return pages.value.filter(item => (item.group + item.label + item.path).toLowerCase().includes(q))
})
watch(query, () => { selected.value = 0 })
function closeSearch() {
  searchOpen.value = false
  query.value = ''
  selected.value = 0
}
function moveSelection(delta) {
  if (!results.value.length) return
  searchOpen.value = true
  const count = results.value.length
  selected.value = (selected.value + delta + count) % count
  nextTick(() => document.getElementById('page-option-' + selected.value)?.scrollIntoView({ block: 'nearest' }))
}
async function visit(item) {
  if (!item) return
  closeSearch()
  await router.push(item.path)
  mainEl.value?.focus({ preventScroll: true })
}
function onSearchKey(e) {
  if (e.isComposing) return
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault()
    moveSelection(e.key === 'ArrowDown' ? 1 : -1)
  } else if (e.key === 'Enter' && searchOpen.value) {
    e.preventDefault()
    visit(results.value[selected.value])
  } else if (e.key === 'Escape') {
    e.preventDefault()
    closeSearch()
    searchInput.value?.blur()
  }
}
function closePopups(e) {
  if (!accountEl.value?.contains(e.target)) accountOpen.value = false
  if (!searchEl.value?.contains(e.target)) closeSearch()
}

function closeNav(restoreFocus = false) {
  navOpen.value = false
  if (restoreFocus) nextTick(() => toggleEl.value?.focus())
}
async function toggleNav() {
  if (!compactNav.value) {
    collapsed.value = !collapsed.value
    return
  }
  navOpen.value = true
  await nextTick()
  const list = navEl.value?.querySelector('.nav')
  if (list) list.scrollTop = 0
  navEl.value?.querySelector('button[data-close-nav]')?.focus()
}
function onKey(e) {
  if (bare.value || e.isComposing || e.defaultPrevented) return
  if (!navOpen.value) {
    if (e.key === 'Escape' && accountOpen.value) {
      accountOpen.value = false
      accountButton.value?.focus()
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k' &&
        !document.querySelector('[aria-modal="true"], dialog[open]')) {
      e.preventDefault()
      searchInput.value?.focus()
      searchInput.value?.select()
    }
    return
  }
  if (e.key === 'Escape') {
    e.preventDefault()
    closeNav(true)
    return
  }
  if (e.key !== 'Tab') return
  const controls = [...navEl.value.querySelectorAll('a[href], button:not([disabled])')]
    .filter(el => el.getClientRects().length)
  if (document.activeElement === (e.shiftKey ? controls[0] : controls.at(-1))) {
    e.preventDefault()
    const next = e.shiftKey ? controls.at(-1) : controls[0]
    next?.focus()
  }
}
async function navigate() {
  if (!navOpen.value) return
  closeNav()
  await nextTick()
  mainEl.value?.focus({ preventScroll: true })
}

watch(() => route.fullPath, () => {
  closeNav()
  closeSearch()
  accountOpen.value = false
})
// 控制台进入时才探测运行状态，公开页面的身份判断由路由守卫负责。
watch(bare, async isBare => {
  if (isBare) return
  health.value = null
  try { health.value = await api.health() } catch { health.value = { ok: false } }
}, { immediate: true })

onMounted(() => {
  compactQuery.addEventListener('change', syncWidth)
  window.addEventListener('keydown', onKey)
  window.addEventListener('pointerdown', closePopups)
  window.addEventListener('focusin', closePopups)
})
onUnmounted(() => {
  compactQuery.removeEventListener('change', syncWidth)
  window.removeEventListener('keydown', onKey)
  window.removeEventListener('pointerdown', closePopups)
  window.removeEventListener('focusin', closePopups)
})

async function logout() {
  accountOpen.value = false
  await auth.logout()
  router.replace('/admin/login')
}
</script>

<template>
  <router-view v-if="bare" />

  <div v-else class="app" :class="{ 'nav-collapsed': collapsed && !compactNav }">
    <a class="skip-link" href="#main-content" :inert="navOpen">跳到主内容</a>
    <header class="topbar" :inert="navOpen">
      <div class="brand-row">
        <button ref="toggleEl" class="tb-nav tool-icon" aria-controls="app-side"
          :aria-expanded="compactNav ? navOpen : !collapsed"
          :aria-label="compactNav || collapsed ? '展开导航' : '收起导航'" @click="toggleNav">
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 6h18M3 12h18M3 18h18"/></svg>
        </button>
        <router-link class="brand" :to="auth.has('admin.dashboard') ? '/admin/dashboard' : '/account'">
          <CivilMark />民法典智能问答
        </router-link>
      </div>

      <div ref="searchEl" class="nav-search" :class="{ expanded: searchOpen }" role="search">
        <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="10" cy="10" r="6.6"/><path d="m15 15 5.5 5.5"/></svg>
        <input ref="searchInput" v-model="query" type="search" role="combobox" autocomplete="off"
          aria-label="查找控制台页面" aria-autocomplete="list" aria-controls="page-options"
          :aria-expanded="searchOpen" :aria-activedescendant="searchOpen && results[selected] ? 'page-option-' + selected : undefined"
          placeholder="查找页面" aria-keyshortcuts="Control+k Meta+k"
          @focus="searchOpen = true" @click="searchOpen = true" @input="searchOpen = true" @keydown="onSearchKey" />
        <kbd v-if="!searchOpen" aria-hidden="true">Ctrl K</kbd>
        <div v-show="searchOpen" id="page-options" role="listbox" aria-label="匹配的页面" class="page-results">
          <div v-for="(item, index) in results" :id="'page-option-' + index" :key="item.path"
            role="option" :aria-selected="index === selected" @mousedown.prevent @click="visit(item)">
            <span>{{ item.label }}</span><small>{{ item.group }}</small>
          </div>
          <p v-if="!results.length" role="status">没有匹配的页面</p>
        </div>
      </div>

      <div class="tb-actions">
        <button class="tool-icon theme-btn" type="button" :title="themeLabel" :aria-label="themeLabel" @click="cycleTheme">
          <svg v-if="theme === 'light'" viewBox="0 0 24 24" aria-hidden="true"><path d="M21 12.8A8.5 8.5 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>
          <svg v-else viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.4 1.4M17.6 17.6 19 19M19 5l-1.4 1.4M6.4 17.6 5 19"/></svg>
        </button>
        <div ref="accountEl" class="account-anchor">
          <button ref="accountButton" class="avatar" type="button" :aria-label="'账号菜单，' + name" :title="name"
            :aria-expanded="accountOpen" aria-controls="account-links" @click="accountOpen = !accountOpen">
            {{ Array.from(name)[0]?.toUpperCase() }}
          </button>
          <div v-show="accountOpen" id="account-links" class="account-links">
            <strong>{{ name }}</strong>
            <span>{{ roleLabel(auth.user.value?.role) }}</span>
            <router-link to="/account" @click="accountOpen = false">我的账号</router-link>
            <button type="button" @click="logout">退出登录</button>
          </div>
        </div>
      </div>
    </header>

    <div v-if="navOpen" class="drawer-mask" @click="closeNav(true)"></div>
    <aside id="app-side" ref="navEl" class="side" :class="{ open: navOpen }" aria-label="控制台侧栏"
      :role="navOpen ? 'dialog' : undefined" :aria-modal="navOpen || undefined" :inert="compactNav && !navOpen">
      <AppSidebar :health="health" :menus="auth.menus.value" @navigate="navigate" @close="closeNav(true)" />
    </aside>

    <main id="main-content" ref="mainEl" class="main" tabindex="-1" :inert="navOpen">
      <header v-if="route.meta.perm !== 'admin.dashboard'" class="page-head">
        <router-link v-if="currentParent" :to="currentParent.path">返回{{ currentParent.label }}</router-link>
        <h1>{{ title }}</h1>
        <div v-if="route.meta.sub" class="desc">{{ route.meta.sub }}</div>
      </header>
      <router-view />
    </main>
  </div>
</template>
