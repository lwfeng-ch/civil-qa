import { createApp } from 'vue'
import { createRouter, createWebHistory } from 'vue-router'
import App from './App.vue'
import './styles.css'

import Chat from './views/Chat.vue'
import Login from './views/Login.vue'
import Dashboard from './views/Dashboard.vue'
import Bench from './views/Bench.vue'
import Retrieval from './views/Retrieval.vue'
import Corpus from './views/Corpus.vue'
import Eval from './views/Eval.vue'
import Traces from './views/Traces.vue'
import Settings from './views/Settings.vue'
import ModelSettings from './views/ModelSettings.vue'
import ObsOverview from './views/ObsOverview.vue'
import ObsTraces from './views/ObsTraces.vue'
import ObsTraceDetail from './views/ObsTraceDetail.vue'
import ObsSessions from './views/ObsSessions.vue'
import ObsCalls from './views/ObsCalls.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', component: Chat, meta: { layout: 'user', title: '问答' } },
    // 登录页用 blank 布局：不渲染侧栏，也不受 401 跳转逻辑影响（req 会跳过 /auth/login）
    { path: '/admin/login', component: Login, meta: { layout: 'blank', title: '登录' } },
    { path: '/admin', redirect: '/admin/dashboard' },
    { path: '/admin/dashboard', component: Dashboard, meta: { title: '概览', sub: '语料规模、索引状态与最近运行' } },
    { path: '/admin/bench', component: Bench, meta: { title: '问答测试台', sub: '流式观察循环决策、证据入池与验收判定' } },
    { path: '/admin/retrieval', component: Retrieval, meta: { title: '检索调试', sub: '查询理解、召回明细与元数据先验系数' } },
    { path: '/admin/corpus', component: Corpus, meta: { title: '语料浏览', sub: '按编章筛选、全文检索与条文核对' } },
    { path: '/admin/eval', component: Eval, meta: { title: '评测集', sub: '逐题跑分与六项指标汇总' } },
    { path: '/admin/traces', component: Traces, meta: { title: '运行轨迹', sub: '一行一事件，可复算每次决策' } },
    { path: '/admin/settings', component: Settings, meta: { title: '参数配置', sub: '门控阈值、检索策略与验收开关' } },
    // 模型与 API 单列一页：涉及密钥安全与「换向量模型要重建索引」，不适合混在参数配置里
    { path: '/admin/models', component: ModelSettings, meta: { title: '模型与 API', sub: '切换对话模型、配置个人密钥与上下文窗口' } },

    // 监控平台：与问答同进程同端口，数据来自 data/observability.db
    { path: '/obs', redirect: '/obs/overview' },
    { path: '/obs/overview', component: ObsOverview, meta: { title: '指标看板', sub: '请求量、延迟分位、通过率与外部调用消耗' } },
    { path: '/obs/traces', component: ObsTraces, meta: { title: '调用链路', sub: '每次作答一条 trace，可下钻到 span 与事件' } },
    { path: '/obs/traces/:id', component: ObsTraceDetail, meta: { title: '链路详情', sub: '调用瀑布、span 输入输出与编排事件' } },
    { path: '/obs/sessions', component: ObsSessions, meta: { title: '会话与问答记录', sub: '消息正文来自会话库，状态与耗时来自观测库' } },
    { path: '/obs/calls', component: ObsCalls, meta: { title: '外部接口调用', sub: '每次出网调用的完整输入输出与 token 用量' } },

    { path: '/:pathMatch(.*)*', redirect: '/' }
  ]
})

createApp(App).use(router).mount('#app')
