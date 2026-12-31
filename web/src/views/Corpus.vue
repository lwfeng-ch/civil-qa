<script setup>
/**
 * 语料浏览。
 *
 * 信息层级（改造前「搜索框 + 编筛选」占一整张卡，列表里条号 / 编 / 内容 / 字数 / 状态五列
 * 每列都差不多宽，正文只有 120 字的截断，读起来像在看元数据而不是法条）：
 *   ① 筛选条：搜索框与编筛选合成一条（查询动作放在右端），不再单独占一张卡；
 *   ② 列表以「条文正文摘要」为主列，条号列等宽、状态列窄，正文可读性优先；
 *   ③ 详情抽屉补「编 / 章 / 节」面包屑，让人知道这条在法典里的位置。
 *
 * 四态：加载（骨架）/ 错误（.state-err + 重试）/ 空（带下一步）/ 有数据。
 */
import { nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api'

const route = useRoute()
const router = useRouter()
const invalidLink = ref(false)
const articleIdFormat = /^《[^《》#\x00-\x1f]{1,80}》#第[1-9]\d{0,4}条$/u
const q = ref('')
const part = ref('')
const page = ref(1)
const size = 20
const data = ref({ total: 0, items: [] })
const parts = ref([])
const loading = ref(false)
const detail = ref(null)
const detailErr = ref('')
const detailId = ref('')
const detailEl = ref(null)
const searchEl = ref(null)
let returnTo = null
let detailRequest = 0
let listRequest = 0
const err = ref('')

const pageCount = ref(1)

async function load() {
  const request = ++listRequest
  loading.value = true
  err.value = ''
  try {
    const d = await api.articles({ q: q.value, part: part.value, page: page.value, size })
    if (request !== listRequest) return
    data.value = d
    pageCount.value = Math.max(1, Math.ceil((d.total || 0) / size))
  } catch (e) {
    if (request !== listRequest) return
    err.value = e.message
    data.value = { total: 0, items: [] }
  } finally {
    if (request === listRequest) loading.value = false
  }
}

async function loadDetail(id) {
  const request = ++detailRequest
  detailErr.value = ''
  try {
    const article = await api.article(id)
    if (request !== detailRequest) return
    if (article?.id !== id) {
      detailErr.value = '返回的条号与链接不一致，请重试或返回条文列表。'
      return
    }
    detail.value = article
  } catch (e) {
    if (request === detailRequest) detailErr.value = e.status === 404
      ? '当前语料库中未找到这条法条，可关闭详情并搜索其他条文。'
      : e.message
  }
}

async function open(id, trigger) {
  detailRequest++
  returnTo = trigger
  detail.value = null
  detailErr.value = ''
  detailId.value = id
  await nextTick()
  if (!detailEl.value || detailId.value !== id) return
  if (!detailEl.value.open) detailEl.value.showModal()
  detailEl.value.querySelector('button')?.focus()
  await loadDetail(id)
}

function clearArticleQuery() {
  if (!Object.prototype.hasOwnProperty.call(route.query, 'article')) return
  const query = { ...route.query }
  delete query.article
  router.replace({ path: route.path, hash: route.hash, query })
}

function dismissDetail() {
  detailRequest++
  detailEl.value?.close()
  detailId.value = ''
  detailErr.value = ''
  detail.value = null
  const target = returnTo?.isConnected ? returnTo : searchEl.value
  returnTo = null
  nextTick(() => target?.focus())
}

function closeDetail() {
  clearArticleQuery()
  dismissDetail()
}

function followArticleLink(raw) {
  const hasLink = raw !== undefined
  invalidLink.value = hasLink && !(typeof raw === 'string' && articleIdFormat.test(raw))
  if (hasLink && !invalidLink.value) {
    open(raw, null)
  } else if (detailId.value) {
    dismissDetail()
  }
}

watch(() => route.query.article, followArticleLink, { immediate: true })

function onDialogClick(e) {
  if (e.target !== detailEl.value) return
  const box = detailEl.value.getBoundingClientRect()
  if (e.clientX < box.left || e.clientX > box.right || e.clientY < box.top || e.clientY > box.bottom) closeDetail()
}

function trapTab(e) {
  const nodes = [...detailEl.value.querySelectorAll('button:not([disabled]),[tabindex="0"]')]
  if (document.activeElement !== (e.shiftKey ? nodes[0] : nodes.at(-1))) return
  e.preventDefault()
  const target = e.shiftKey ? nodes.at(-1) : nodes[0]
  target?.focus()
}

function resetFilters() {
  q.value = ''
  part.value = ''
  page.value = 1
  load()
}

function go(delta) {
  const next = page.value + delta
  if (next < 1 || next > pageCount.value) return
  page.value = next
  load()
}

let timer = null
onUnmounted(() => { detailRequest++; listRequest++; clearTimeout(timer) })
watch(q, () => {
  clearTimeout(timer)
  timer = setTimeout(() => { page.value = 1; load() }, 300)
})
watch(part, () => { page.value = 1; load() })

onMounted(() => {
  api.parts().then(result => { parts.value = result }).catch(() => {})
  load()
})

// 条号列统一等宽：`第X条` 的中文数字位数不同，靠等宽字体 + tabular-nums 对齐。
// 不再按 `《民法典》#` 硬切 id：语料里有 20+ 部法，切不掉前缀会把整串 id 露出来。
function shortNo(a) {
  return a.article_no_cn || String(a.id || '').replace(/^《[^》]*》#/, '')
}

// 法名简称：条号列上方的小字，用来消歧。
// 为什么必须显示：语料有 20+ 部法，每部法都有「第一条」，
// 只显示条号时列表会出现一整屏的「第一条」，读者无法分辨是哪部法——
// 这不是样式问题，是"两个不同实体看起来一模一样"的信息缺陷。
function lawShort(a) {
  return a.law_abbr || a.law || String(a.id || '').replace(/^《([^》]*)》.*$/, '$1') || '—'
}

// 抽屉标题：法名取全称，与条号分开渲染，避免「中华人民共和国民法典第一条」糊成一串
function lawTitle(d) {
  return `《${d.law || d.law_abbr || '民法典'}》${d.article_no_cn || ''}`
}
</script>

<template>
  <!-- ① 筛选条：一个表单、一行布局，查询动作在右端 -->
  <div class="card">
    <div v-if="invalidLink" class="state-err" role="alert">
      <span>链接中缺少有效的法名和条号，可在下方检索条文。</span>
      <button class="btn sm" @click="clearArticleQuery">返回条文列表</button>
    </div>
    <div class="row wrap" style="align-items: flex-end">
      <div style="flex: 1 1 260px; min-width: 0">
        <label class="field" for="cp-q">全文 / 条号检索</label>
        <input
          id="cp-q"
          ref="searchEl"
          v-model="q"
          class="input"
          placeholder="例如：定金、第五百七十七条、押金"
          @keydown.enter="page = 1; load()"
        />
      </div>
      <div style="flex: 0 1 200px; min-width: 150px">
        <label class="field" for="cp-part">按编筛选</label>
        <select id="cp-part" v-model="part" class="select">
          <option value="">全部编（{{ data.total }}）</option>
          <option v-for="p in parts" :key="p.name" :value="p.name">{{ p.name }}（{{ p.count }}）</option>
        </select>
      </div>
      <button class="btn" :disabled="loading" @click="page = 1; load()">
        {{ loading ? '检索中…' : '检索' }}
      </button>
      <button class="btn ghost" :disabled="loading || (!q && !part)" @click="resetFilters">重置</button>
    </div>
  </div>

  <!-- ② 列表 -->
  <div class="card tight" style="margin-top: var(--sp-3)">
    <div class="card-head">
      条文列表
      <span class="hint">{{ data.total }} 条 · 第 {{ page }} / {{ pageCount }} 页</span>
    </div>

    <div v-if="err" class="card-body">
      <div class="state-err" role="alert">
        <span class="strong">检索失败</span>
        <span class="small">{{ err }}</span>
      </div>
      <div class="empty sm">
        若提示「语料库不存在」，先执行 <span class="mono">python -m app.cli ingest</span> 建库。
        <div style="margin-top: var(--sp-2)"><button class="btn sm" @click="load">重试</button></div>
      </div>
    </div>

    <div v-else-if="loading && !data.items.length" class="card-body">
      <span class="skeleton" style="display: block; width: 70%"></span>
      <span class="skeleton" style="display: block; width: 92%; margin-top: var(--sp-2)"></span>
      <span class="skeleton" style="display: block; width: 84%; margin-top: var(--sp-2)"></span>
      <span class="skeleton" style="display: block; width: 61%; margin-top: var(--sp-2)"></span>
    </div>

    <div v-else-if="!data.items.length" class="empty">
      没有匹配的条文。换个关键词，或点「重置」清掉筛选条件。
      <div style="margin-top: var(--sp-2)"><button class="btn sm ghost" @click="resetFilters">重置筛选</button></div>
    </div>

    <div v-else class="table-scroll">
      <table class="table">
        <caption>点击任意一行查看条文原文与效力信息</caption>
        <thead>
          <tr>
            <th style="width: 170px">法典 · 条号</th>
            <th>条文正文摘要</th>
            <th class="num" style="width: 74px">字数</th>
            <th style="width: 78px">状态</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="a in data.items"
            :key="a.id"
            class="rowlink"
            tabindex="0"
            aria-haspopup="dialog"
            @click="open(a.id, $event.currentTarget)"
            @keydown.enter.prevent="open(a.id, $event.currentTarget)"
            @keydown.space.prevent="open(a.id, $event.currentTarget)"
          >
            <!-- 法名 + 条号合成一个唯一标识：单看条号时 20 部法都是「第一条」，
                 必须带上法名才能区分。两行排布，法名在上一行做小字。 -->
            <td class="nowrap">
              <div class="xsmall dim">{{ lawShort(a) }}</div>
              <div class="strong mono" style="margin-top: 1px">{{ shortNo(a) }}</div>
            </td>
            <!-- 主列：正文摘要占最多空间；编 / 章降为上方一行小字。
                 单行法没有「编」（part 为空），此时只显示章，不留一个空占位。 -->
            <td>
              <div class="xsmall dim">
                <template v-if="a.part">{{ a.part }} / </template>{{ a.chapter || '—' }}
              </div>
              <div class="strong small snippet-line">{{ a.snippet }}…</div>
            </td>
            <td class="num mono">{{ a.char_len }}</td>
            <td><span class="tag" :class="a.status === '现行有效' ? 'ok' : 'warn'">{{ a.status }}</span></td>
          </tr>
        </tbody>
      </table>
    </div>

    <div class="pager">
      <span>共 {{ data.total }} 条</span>
      <button class="btn sm" :disabled="page <= 1 || loading" @click="go(-1)">上一页</button>
      <span class="mono">{{ page }} / {{ pageCount }}</span>
      <button class="btn sm" :disabled="page >= pageCount || loading" @click="go(1)">下一页</button>
    </div>
  </div>

  <!-- ③ 原文抽屉 -->
  <dialog v-if="detailId" ref="detailEl" class="drawer corpus-detail" aria-modal="true" :aria-label="`条文 ${detailId}`"
          @cancel.prevent="closeDetail" @click="onDialogClick" @keydown.tab="trapTab">
    <div class="dh">
      <div v-if="detail" style="min-width: 0">
        <div class="strong">《{{ detail.law || detail.law_abbr || '民法典' }}》{{ detail.article_no_cn }}</div>
        <!-- 层级路径做成面包屑：编 / 章 / 节。单行法没有编，直接从章起，不显示空占位 -->
        <div class="small dim crumb-path">
          <span v-if="detail.part">{{ detail.part }}</span>
          <span v-if="detail.part" class="ph-sep">/</span>
          <span>{{ detail.chapter || '—' }}</span>
          <template v-if="detail.section">
            <span class="ph-sep">/</span>
            <span>{{ detail.section }}</span>
          </template>
        </div>
      </div>
      <strong v-else>法条原文</strong>
      <button class="btn sm ghost" autofocus @click="closeDetail">关闭</button>
    </div>
    <div v-if="detail" class="db" tabindex="0" aria-label="条文原文与效力信息">
      <div class="law-text">{{ detail.text }}</div>
      <div class="divider"></div>
      <div class="kv">
        <span class="k">条号</span><span class="v mono">{{ detail.article_no_cn }}（{{ detail.article_no }}）</span>
        <span class="k">字数</span><span class="v mono">{{ detail.char_len }}</span>
        <span class="k">效力</span><span class="v">{{ detail.status }} · {{ detail.effective_date }}</span>
        <span class="k">来源</span><span class="v mono small">{{ detail.source_file }}</span>
      </div>
    </div>
    <div v-else-if="detailErr" class="db">
      <div class="state-err" role="alert">条文读取失败 · {{ detailErr }}</div>
      <button class="btn sm" @click="loadDetail(detailId)">重试</button>
    </div>
    <div v-else class="db muted" role="status">正在读取法条原文…</div>
  </dialog>
</template>

<style scoped>
.corpus-detail { margin: 0 0 0 auto; min-height: 100vh; min-height: 100dvh; max-height: 100dvh; max-width: 100%; padding: 0; border: 0; border-left: 1px solid var(--line); color: var(--text); }
.corpus-detail::backdrop { background: var(--mask); }
.corpus-detail .db { overscroll-behavior: contain; }
.corpus-detail .law-text { white-space: pre-wrap; }
@media (max-width: 640px) {
  .corpus-detail { inset: auto 0 0; width: 100%; min-height: 0; height: min(85dvh, 45rem); border-radius: 20px 20px 0 0; border: 0; }
  .corpus-detail .db { padding-bottom: max(var(--sp-5), env(safe-area-inset-bottom)); }
}
/* 只做版式，零色值 */
.crumb-path {
  display: flex;
  align-items: center;
  gap: var(--sp-1);
  flex-wrap: wrap;
  margin-top: 4px;
  line-height: 1.7;
}

/* 摘要行：最多两行，超出省略。条文摘要长短差异极大（40–900 字），
   不限行数会让表格行高在 2 行与 6 行之间跳，扫读时完全失去节奏。 */
.snippet-line {
  margin-top: 2px;
  line-height: 1.7;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
</style>
