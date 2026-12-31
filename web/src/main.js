import { createApp, defineAsyncComponent } from 'vue'
import { createRouter, createWebHistory } from 'vue-router'
import { internalReturnPath, workspaceEntry } from './api'
import App from './App.vue'
import './styles/index.css'

/**
 * 路由按视图懒加载。
 *
 * 为什么值得改：改造前 17 个视图全部静态 import，首屏 JS 205KB，
 * 而问答页（普通用户唯一会打开的页面）根本不需要监控台与参数配置的代码。
 * 拆成 chunk 后首屏只付「问答页 + 外壳」的代价，后台页面在点击时才下载。
 *
 * 例外：Chat 与 Login 保持静态 —— 前者是默认路由（懒加载等于多一次往返），
 * 后者是未登录时的第一跳，两者都在首屏关键路径上。
 */
import Chat from './views/Chat.vue'
import Login from './views/Login.vue'
import Register from './views/Register.vue'
import Forbidden from './views/Forbidden.vue'
import { load as loadAuth, useAuth } from './useAuth'

const Dashboard = defineAsyncComponent(() => import('./views/Dashboard.vue'))
const Bench = defineAsyncComponent(() => import('./views/Bench.vue'))
const Retrieval = defineAsyncComponent(() => import('./views/Retrieval.vue'))
const Corpus = defineAsyncComponent(() => import('./views/Corpus.vue'))
const Feedback = defineAsyncComponent(() => import('./views/Feedback.vue'))
const Eval = defineAsyncComponent(() => import('./views/Eval.vue'))
const Traces = defineAsyncComponent(() => import('./views/Traces.vue'))
const Settings = defineAsyncComponent(() => import('./views/Settings.vue'))
const ModelSettings = defineAsyncComponent(() => import('./views/ModelSettings.vue'))
const Users = defineAsyncComponent(() => import('./views/Users.vue'))
const Roles = defineAsyncComponent(() => import('./views/Roles.vue'))
const Audit = defineAsyncComponent(() => import('./views/Audit.vue'))
const Account = defineAsyncComponent(() => import('./views/Account.vue'))
const ObsOverview = defineAsyncComponent(() => import('./views/ObsOverview.vue'))
const ObsTraces = defineAsyncComponent(() => import('./views/ObsTraces.vue'))
const ObsTraceDetail = defineAsyncComponent(() => import('./views/ObsTraceDetail.vue'))
const ObsSessions = defineAsyncComponent(() => import('./views/ObsSessions.vue'))
const ObsCalls = defineAsyncComponent(() => import('./views/ObsCalls.vue'))
const NotFound = defineAsyncComponent(() => import('./views/NotFound.vue'))

/**
 * 站内文档标题：浏览器标签页 / 前进后退历史 / 答辩演示投屏时都要能一眼看出在哪一页。
 * 格式统一为「页面名 · 民法典智能问答」，与页头宋体标题同源。
 *
 * `meta.perm` 是**菜单与路由同源**的落点：它必须与后端 app/auth/rbac.py::MENU_SPEC
 * 的权限点逐字一致，否则会出现「菜单里有、点进去说没权限」或反过来的幽灵入口。
 * tests/test_rbac.py 有一条守卫在机械比对这两处。
 */
const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', component: Chat, meta: { layout: 'user', title: '问答', docTitle: '民事法律咨询' } },
    // 登录/注册页用 blank 布局：不渲染侧栏，也不受 401 跳转逻辑影响（req 会跳过 /auth/login）
    { path: '/admin/login', component: Login, meta: { layout: 'blank', title: '登录', docTitle: '登录' } },
    { path: '/admin/register', component: Register, meta: { layout: 'blank', title: '注册', docTitle: '注册' } },
    { path: '/403', component: Forbidden, meta: { layout: 'blank', title: '无权限', docTitle: '无权限' } },
    { path: '/admin', redirect: '/admin/dashboard' },
    {
      path: '/admin/dashboard',
      component: Dashboard,
      meta: { title: '总览', sub: '法条收录情况、回答质量与最近作答', docTitle: '总览', perm: 'admin.dashboard' }
    },
    {
      path: '/admin/bench',
      component: Bench,
      meta: { title: '单次作答', sub: '提问一次，逐步查看系统如何理解问题、查找法条与核对引用', docTitle: '单次作答', perm: 'admin.bench' }
    },
    {
      path: '/admin/retrieval',
      component: Retrieval,
      meta: { title: '法条检索', sub: '输入一个问题，查看系统理解出的案由与找到的法条', docTitle: '法条检索', perm: 'admin.retrieval' }
    },
    {
      path: '/admin/corpus',
      component: Corpus,
      meta: { title: '法条浏览', sub: '按编章筛选、全文查找与逐条核对', docTitle: '法条浏览', perm: 'admin.corpus' }
    },
    {
      path: '/admin/feedback',
      component: Feedback,
      meta: { title: '反馈审阅', sub: '核对用户意见和原始答复，将采纳的问题整理为回归题', docTitle: '反馈审阅', perm: 'admin.feedback' }
    },
    {
      path: '/admin/eval',
      component: Eval,
      meta: { title: '质量评测', sub: '用标准题库检验回答是否准确、是否找全法条、成本多少', docTitle: '质量评测', perm: 'admin.eval' }
    },
    {
      path: '/admin/traces',
      component: Traces,
      meta: { title: '作答记录', sub: '每一次作答的完整经过，可逐条回看', docTitle: '作答记录', perm: 'admin.traces' }
    },
    {
      path: '/admin/settings',
      component: Settings,
      meta: { title: '参数设置', sub: '查找策略、回答质量要求与相关开关（仅管理员可见）', docTitle: '参数设置', perm: 'admin.config.read' }
    },
    // 模型与 API 单列一页：涉及密钥安全与「换向量模型要重建索引」，不适合混在参数配置里
    {
      path: '/admin/models',
      component: ModelSettings,
      meta: { title: '模型与密钥', sub: '切换作答模型、配置个人密钥（仅管理员可见）', docTitle: '模型与密钥', perm: 'admin.models' }
    },
    // 身份与审计：基础数据管理 + 日志审计 + 我的账号
    {
      path: '/admin/users',
      component: Users,
      meta: { title: '用户', sub: '创建账号、调整角色、禁用与重置密码', docTitle: '用户', perm: 'admin.users' }
    },
    {
      path: '/admin/roles',
      component: Roles,
      meta: { title: '角色权限', sub: '谁能看到哪些页面、能改哪些设置', docTitle: '角色权限', perm: 'admin.roles' }
    },
    {
      path: '/admin/audit',
      component: Audit,
      meta: { title: '操作日志', sub: '登录、越权尝试、设置变更与授权的完整记录', docTitle: '操作日志', perm: 'admin.audit' }
    },
    {
      path: '/account',
      component: Account,
      meta: { title: '我的账号', sub: '显示名、密码与登录设备管理', docTitle: '我的账号' }
    },

    // 监控平台：与问答同进程同端口，数据来自 data/observability.db
    { path: '/obs', redirect: '/obs/overview' },
    {
      path: '/obs/overview',
      component: ObsOverview,
      meta: { title: '运行概况', sub: '提问量、响应快慢、作答完成情况与模型调用消耗', docTitle: '运行概况', perm: 'monitor.read' }
    },
    {
      path: '/obs/traces',
      component: ObsTraces,
      meta: { title: '作答明细', sub: '每次作答对应一条记录，可展开查看每一步', docTitle: '作答明细', perm: 'monitor.read' }
    },
    {
      path: '/obs/traces/:id',
      component: ObsTraceDetail,
      meta: { title: '作答详情', sub: '每一步的耗时、输入与输出', crumb: '作答详情', docTitle: '作答详情', perm: 'monitor.read' }
    },
    {
      path: '/obs/sessions',
      component: ObsSessions,
      meta: { title: '会话记录', sub: '每一次提问与回答的完整内容', docTitle: '会话记录', perm: 'monitor.read' }
    },
    {
      path: '/obs/calls',
      component: ObsCalls,
      meta: { title: '模型调用', sub: '每次调用模型的输入输出与消耗', docTitle: '模型调用', perm: 'monitor.read' }
    },

    // 未匹配的路径不再静默跳回问答页：那会让「手误输错的 URL」看起来像系统故障。
    // 给一个明确的 404 页 + 回控制台的出口。
    { path: '/:pathMatch(.*)*', component: NotFound, meta: { title: '页面不存在', docTitle: '页面不存在' } }
  ],
  scrollBehavior(to, from, saved) {
    // 浏览器前进后退回到原位置；新页面回顶部（长表格页尤其需要）
    return saved || { top: 0 }
  }
})

/**
 * 路由守卫：先确认身份，再判定权限。
 *
 * 顺序必须是「load → 判断」，不能只判断 —— Cookie 是 HttpOnly，刷新页面后
 * 前端的 user 是空的，直接判断会把已登录用户误弹到登录页。
 */
router.beforeEach(async (to) => {
  const auth = useAuth()
  // 公开页（问答 / 登录 / 注册 / 403）不需要身份，也不该因 /me 失败而阻塞
  const isPublic = ['user', 'blank'].includes(to.meta.layout) || to.path === '/403'
  if (isPublic) {
    // 已登录访问登录页时直接回控制台，避免「登录成功后又手动点回来」的空转
    if (to.path === '/admin/login' && !to.query.stay) {
      await loadAuth()
      if (auth.isLoggedIn.value) return internalReturnPath(to.query.next, workspaceEntry(auth))
    }
    return true
  }
  if (!auth.ready.value) await loadAuth()
  if (!auth.isLoggedIn.value) {
    return { path: '/admin/login', query: { next: to.fullPath } }
  }
  const perm = to.meta.perm
  if (perm && !auth.has(perm)) {
    return { path: '/403', query: { need: perm, from: to.fullPath } }
  }
  return true
})

router.afterEach((to) => {
  const name = to.meta.docTitle || to.meta.title
  document.title = name ? `${name} · 民法典智能问答` : '民法典智能问答'
})

createApp(App).use(router).mount('#app')
