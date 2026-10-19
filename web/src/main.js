import { createApp } from 'vue'
import { createRouter, createWebHistory } from 'vue-router'
import App from './App.vue'
import './styles.css'

import Chat from './views/Chat.vue'
import Dashboard from './views/Dashboard.vue'
import Bench from './views/Bench.vue'
import Retrieval from './views/Retrieval.vue'
import Corpus from './views/Corpus.vue'
import Eval from './views/Eval.vue'
import Traces from './views/Traces.vue'
import Settings from './views/Settings.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', component: Chat, meta: { layout: 'user', title: '问答' } },
    { path: '/admin', redirect: '/admin/dashboard' },
    { path: '/admin/dashboard', component: Dashboard, meta: { title: '概览', sub: '语料规模、索引状态与最近运行' } },
    { path: '/admin/bench', component: Bench, meta: { title: '问答测试台', sub: '流式观察循环决策、证据入池与验收判定' } },
    { path: '/admin/retrieval', component: Retrieval, meta: { title: '检索调试', sub: '查询理解、召回明细与元数据先验系数' } },
    { path: '/admin/corpus', component: Corpus, meta: { title: '语料浏览', sub: '按编章筛选、全文检索与条文核对' } },
    { path: '/admin/eval', component: Eval, meta: { title: '评测集', sub: '逐题跑分与六项指标汇总' } },
    { path: '/admin/traces', component: Traces, meta: { title: '运行轨迹', sub: '一行一事件，可复算每次决策' } },
    { path: '/admin/settings', component: Settings, meta: { title: '参数配置', sub: '门控阈值、检索策略与验收开关' } },
    { path: '/:pathMatch(.*)*', redirect: '/' }
  ]
})

createApp(App).use(router).mount('#app')
