<script setup>
/**
 * 应用外壳（layout shell）。
 *
 * 职责边界：
 *   1. 决定「裸页」还是「控制台壳」——裸页（问答 / 登录）只渲染 router-view；
 *   2. 提供唯一的页头渲染点（§ 编号 + 宋体标题 + 描述），页面自己不写页头；
 *   3. 承担移动端导航抽屉、键盘可达（Esc 关闭 / 焦点回收）、主题切换。
 *
 * 改造前的问题（已修）：
 *   - `<slot name="actions">` 挂在 router-view 外面，**永远渲染不出内容**，
 *     页面想放操作按钮只能各自在卡片里另起一行 → 现已删除，动作收敛到页面内。
 *   - 侧栏在 ≤860px 直接 display:none，没有替代入口 → 现改为抽屉 + 顶栏。
 *   - 编号只按「完全匹配」计算，详情页（/obs/traces/:id）会掉到 § —，
 *     现按前缀归属父级，编号连续不断档。
 */
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from './api'
import AppSidebar from './components/AppSidebar.vue'
import { THEMES, cycleTheme, theme } from './useTheme'
import { useAuth } from './useAuth'

const route = useRoute()
const router = useRouter()
const auth = useAuth()

const health = ref(null)
const navOpen = ref(false)
const navEl = ref(null)
const toggleEl = ref(null)

// blank（登录页）与 user（问答页）都脱离后台侧栏骨架，只渲染 router-view
const bare = computed(() => ['user', 'blank'].includes(route.meta.layout))

// 面包屑的「导航项」改为由**后端下发的菜单**派生，不再写死 12 项。
// 写死时，一个没有 admin.users 权限的角色在 /admin/users 上会看到「CONSOLE」这种
// 兜底眉标——面包屑会因此说谎（它假装那一页属于控制台导航）。现在没权限的路径
// 根本不在菜单里，兜底文案反而诚实。
const FLAT = computed(() => {
  const out = []
  for (const g of auth.menus.value || []) {
    for (const i of g.items || []) out.push({ path: i.path, group: g.group, label: i.label })
  }
  return out
})

const current = computed(() => {
  const flat = FLAT.value
  const exact = flat.findIndex(n => n.path === route.path)
  if (exact >= 0) return { ...flat[exact], idx: exact }
  // 详情页（/obs/traces/:id）归到父级导航项
  const parent = flat.findIndex(n => route.path.startsWith(n.path + '/'))
  return parent >= 0 ? { ...flat[parent], idx: parent } : null
})

// 页头眉标：§ 编号 · 分组 / 当前页。详情页把「链路详情」作为第三段补上，
// 让「一个大类下具体在看哪一条」在眉标里就能读出来。
const crumb = computed(() => {
  const g = current.value?.group || 'CONSOLE'
  const leaf = route.meta.crumb || route.meta.title || ''
  return { group: g, leaf }
})

const title = computed(() => route.meta.title || '')
const sub = computed(() => route.meta.sub || '')
const themeLabel = computed(() => (theme.value === 'light' ? '浅色' : '深色'))

function closeNav(restoreFocus = false) {
  navOpen.value = false
  if (restoreFocus && toggleEl.value) toggleEl.value.focus()
}

async function openNav() {
  navOpen.value = true
  await nextTick()
  const first = navEl.value?.querySelector('.nav a')
  if (first) first.focus()
}

function onKey(e) {
  if (e.key === 'Escape' && navOpen.value) closeNav(true)
}

// 路由一变就关抽屉：移动端点完导航必须看到新页面，而不是还盖着抽屉
watch(() => route.fullPath, () => { navOpen.value = false })

onMounted(async () => {
  window.addEventListener('keydown', onKey)
  try { health.value = await api.health() } catch (e) { health.value = { ok: false } }
  // 只在控制台壳里探测身份：bare 布局（问答页 / 登录 / 注册 / 403）不需要它，
  // 而未登录时这里的 401 会把注册页弹回登录页（页面都打不开，注册入口等于没有）。
  // 守卫本身会在进入控制台前 await load()，所以不做这里也不会漏判。
  if (!bare.value) await auth.load()
})
onUnmounted(() => window.removeEventListener('keydown', onKey))

async function logout() {
  // 先清前端状态再跳转：清空后菜单立刻消失，不会在跳转瞬间闪出一份旧菜单
  await auth.logout()
  router.replace('/admin/login')
}
</script>

<template>
  <router-view v-if="bare" />

  <div v-else class="app">
    <a class="skip-link" href="#main-content">跳到主内容</a>

    <!-- 移动端顶栏：≤960px 才显示，是侧栏抽屉的唯一入口 -->
    <header class="topbar">
      <button
        ref="toggleEl"
        class="tb-nav"
        :aria-expanded="navOpen"
        aria-controls="app-side"
        :aria-label="navOpen ? '收起导航' : '展开导航'"
        @click="navOpen ? closeNav(true) : openNav()"
      >
        <span class="bars" aria-hidden="true"></span>
      </button>
      <span class="tb-title">{{ title }}</span>
      <span class="spacer"></span>
      <button class="btn sm ghost" :aria-label="`切换主题，当前${themeLabel}`" @click="cycleTheme">
        <svg v-if="theme === 'light'" viewBox="0 0 24 24" width="15" height="15" aria-hidden="true"><path d="M21 12.8A8.5 8.5 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"/></svg>
        <svg v-else viewBox="0 0 24 24" width="15" height="15" aria-hidden="true"><circle cx="12" cy="12" r="4.2" fill="none" stroke="currentColor" stroke-width="1.7"/><path d="M12 2v2.2M12 19.8V22M2 12h2.2M19.8 12H22M4.9 4.9l1.6 1.6M17.5 17.5l1.6 1.6M19.1 4.9l-1.6 1.6M6.5 17.5l-1.6 1.6" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/></svg>
      </button>
    </header>

    <div v-if="navOpen" class="drawer-mask" @click="closeNav(true)"></div>

    <aside
      id="app-side"
      ref="navEl"
      class="side"
      :class="{ open: navOpen }"
      :aria-label="'控制台侧栏'"
      :aria-hidden="navOpen ? 'false' : null"
    >
      <AppSidebar :health="health" :menus="auth.menus.value" @navigate="closeNav()" @logout="logout" />
    </aside>

    <main id="main-content" class="main" tabindex="-1">
      <header class="page-head">
        <div>
          <div class="ph-overline">
            <span class="ph-crumb">{{ crumb.group }}</span>
            <template v-if="crumb.leaf && crumb.leaf !== title">
              <span class="ph-sep">/</span>
              <span class="ph-crumb">{{ crumb.leaf }}</span>
            </template>
          </div>
          <h2>{{ title }}</h2>
          <div v-if="sub" class="desc">{{ sub }}</div>
        </div>
        <div class="page-actions">
          <button
            class="btn sm ghost theme-btn"
            :title="THEMES.filter(t => t.id !== theme).map(t => t.hint).join('')"
            :aria-label="`切换主题，当前${themeLabel}`"
            @click="cycleTheme"
          >
            <svg v-if="theme === 'light'" viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="M21 12.8A8.5 8.5 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"/></svg>
            <svg v-else viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><circle cx="12" cy="12" r="4.2" fill="none" stroke="currentColor" stroke-width="1.7"/><path d="M12 2v2.2M12 19.8V22M2 12h2.2M19.8 12H22M4.9 4.9l1.6 1.6M17.5 17.5l1.6 1.6M19.1 4.9l-1.6 1.6M6.5 17.5l-1.6 1.6" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/></svg>
          </button>
        </div>
      </header>
      <router-view />
    </main>
  </div>
</template>

<style scoped>
/* 桌面端顶栏不出现；主题切换按钮在页头右侧常驻 */
.theme-btn { min-width: 34px; padding: 4px 8px; }
@media (max-width: 960px) {
  .theme-btn { display: none; }
}
</style>
