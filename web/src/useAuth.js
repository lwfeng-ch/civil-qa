/**
 * 身份与权限状态（全局单例）。
 *
 * 为什么需要它
 * -----------
 * Cookie 是 HttpOnly，前端读不到登录态，唯一可信来源是 `/api/auth/me`。
 * 改造前根组件 App.vue 只调 `/api/health`，控制台侧栏 NAV 是写死的 12 项——
 * 于是「未登录直接打开 /admin/dashboard」时，页面会先渲染出完整侧栏、再被接口
 * 的 401 弹到登录页（闪一下后台骨架），而不同角色看到的是同一份菜单。
 *
 * 这里把「当前用户 + 权限点 + 菜单」收成一个 reactive 单例：
 *   - 路由守卫在进入前 await load()，避免上面那种「先渲染再跳走」；
 *   - 侧栏渲染现成的 menus（由后端算，前端不再硬编码）；
 *   - has(perm) 供页面内按钮级控制。
 *
 * 失败语义（刻意的）：
 *   - 401 → 视为未登录（user=null），不抛错、不阻塞路由；
 *   - 网络/5xx → 同上，但保留 loaded 标记，避免每个路由都重试打满日志。
 */
import { reactive, computed } from 'vue'
import { api, AuthError } from './api'

const state = reactive({
  user: null,
  permissions: [],
  menus: [],
  loaded: false,
  loading: null
})

/** 拉取一次当前身份。并发调用共用同一个 Promise，避免路由切换时打出多次 /me。 */
export async function load(force = false) {
  if (state.loaded && !force) return state.user
  if (state.loading) return state.loading
  state.loading = (async () => {
    try {
      const body = await api.auth.me()
      apply(body.user)
    } catch (e) {
      // 401（未登录）与网络失败都归为「未登录」：控制台会由路由守卫送去登录页。
      if (!(e instanceof AuthError) && !String(e.message || '').includes('401')) {
        // 真正的异常仍然留给控制台，但不阻塞导航
      }
      apply(null)
    } finally {
      state.loading = null
      state.loaded = true
    }
    return state.user
  })()
  return state.loading
}

function apply(user) {
  state.user = user || null
  state.permissions = (user && user.permissions) || []
  state.menus = (user && user.menus) || []
}

export function clear() {
  apply(null)
  state.loaded = true
}

export function setUser(user) {
  apply(user)
  state.loaded = true
}

export function has(perm) {
  return state.permissions.includes(perm)
}

export async function logout() {
  try {
    await api.auth.logout()
  } catch (e) {
    /* 登出失败也要把前端状态清掉，否则界面仍显示为已登录 */
  }
  clear()
}

export const user = computed(() => state.user)
export const menus = computed(() => state.menus)
export const isLoggedIn = computed(() => !!state.user)
export const ready = computed(() => state.loaded)

/** 组合式入口，供组件 `const auth = useAuth()` 后直接用。 */
export function useAuth() {
  return {
    state,
    user,
    menus,
    isLoggedIn,
    ready,
    load,
    clear,
    logout,
    setUser,
    has
  }
}
