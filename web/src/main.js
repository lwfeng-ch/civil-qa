import { createApp, defineAsyncComponent } from 'vue'
import { createRouter, createWebHistory } from 'vue-router'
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
      meta: { title: '概览', sub: '语料规模、索引状态与最近运行', docTitle: '概览', perm: 'admin.dashboard' }
    },
    {
      path: '/admin/bench',
      component: Bench,
      meta: { title: '问答测试台', sub: '流式观察循环决策、证据入池与验收判定', docTitle: '问答测试台', perm: 'admin.bench' }
    },
    {
      path: '/admin/retrieval',
      component: Retrieval,
      meta: { title: '检索调试', sub: '查询理解、召回明细与元数据先验系数', docTitle: '检索调试', perm: 'admin.retrieval' }
    },
    {
      path: '/admin/corpus',
      component: Corpus,
      meta: { title: '语料浏览', sub: '按编章筛选、全文检索与条文核对', docTitle: '语料浏览', perm: 'admin.corpus' }
    },
    {
      path: '/admin/eval',
      component: Eval,
      meta: { title: '评测集', sub: '逐题跑分与六项指标汇总', docTitle: '评测集', perm: 'admin.eval' }
    },
    {
      path: '/admin/traces',
      component: Traces,
      meta: { title: '运行轨迹', sub: '一行一事件，可复算每次决策', docTitle: '运行轨迹', perm: 'admin.traces' }
    },
    {
      path: '/admin/settings',
      component: Settings,
      meta: { title: '参数配置', sub: '门控阈值、检索策略与验收开关', docTitle: '参数配置', perm: 'admin.config.read' }
    },
    // 模型与 API 单列一页：涉及密钥安全与「换向量模型要重建索引」，不适合混在参数配置里
    {
      path: '/admin/models',
      component: ModelSettings,
      meta: { title: '模型与 API', sub: '切换对话模型、配置个人密钥与上下文窗口', docTitle: '模型与 API', perm: 'admin.models' }
    },
    // 身份与审计：基础数据管理 + 日志审计 + 我的账号
    {
      path: '/admin/users',
      component: Users,
      meta: { title: '用户管理', sub: '创建用户、调整角色、禁用与重置密码', docTitle: '用户管理', perm: 'admin.users' }
    },
    {
      path: '/admin/roles',
      component: Roles,
      meta: { title: '角色权限', sub: '权限点目录、自定义角色与授权矩阵', docTitle: '角色权限', perm: 'admin.roles' }
    },
    {
      path: '/admin/audit',
      component: Audit,
      meta: { title: '审计日志', sub: '登录、越权、配置与授权变更的可追溯记录', docTitle: '审计日志', perm: 'admin.audit' }
    },
    {
      path: '/account',
      component: Account,
      meta: { title: '我的账号', sub: '显示名、密码与会话管理', docTitle: '我的账号' }
    },

    // 监控平台：与问答同进程同端口，数据来自 data/observability.db
    { path: '/obs', redirect: '/obs/overview' },
    {
      path: '/obs/overview',
      component: ObsOverview,
      meta: { title: '指标看板', sub: '请求量、延迟分位、通过率与外部调用消耗', docTitle: '指标看板', perm: 'monitor.read' }
    },
    {
      path: '/obs/traces',
      component: ObsTraces,
      meta: { title: '调用链路', sub: '每次作答一条 trace，可下钻到 span 与事件', docTitle: '调用链路', perm: 'monitor.read' }
    },
    {
      path: '/obs/traces/:id',
      component: ObsTraceDetail,
      meta: { title: '链路详情', sub: '调用瀑布、span 输入输出与编排事件', crumb: '链路详情', docTitle: '链路详情', perm: 'monitor.read' }
    },
    {
      path: '/obs/sessions',
      component: ObsSessions,
      meta: { title: '会话与问答记录', sub: '消息正文来自会话库，状态与耗时来自观测库', docTitle: '会话记录', perm: 'monitor.read' }
    },
    {
      path: '/obs/calls',
      component: ObsCalls,
      meta: { title: '外部接口调用', sub: '每次出网调用的完整输入输出与 token 用量', docTitle: '外部调用', perm: 'monitor.read' }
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
      if (auth.isLoggedIn.value) return { path: '/admin/dashboard' }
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
