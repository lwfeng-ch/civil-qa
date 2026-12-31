<script setup>
import { ref, computed, inject, onBeforeUnmount } from 'vue'
import { useRouter } from 'vue-router'
import { useAuth } from '../useAuth'
import { api, fmtPct } from '../api'

const auth = useAuth()
const router = useRouter()
const session = inject('adminDebugSession')
const query = ref(session.value?.question || '房东不退押金怎么办？')
const topK = ref(10)
const diag = ref(null)
const submitted = ref(null)
const loading = ref(false)
const err = ref('')
const dialog = ref(null)
const detailId = ref('')
const detail = ref(null)
const detailErr = ref('')
let detailRequest = 0

const validK = computed(() => Number.isInteger(topK.value) && topK.value >= 3 && topK.value <= 30)
const changed = computed(() => submitted.value &&
  (query.value.trim() !== submitted.value.query || topK.value !== submitted.value.topK))
function toBench() {
  const q = query.value.trim()
  if (!q || !auth.has('admin.bench') || loading.value) return
  session.value = { ...session.value, question: q }
  router.push('/admin/bench')
}

const examples = [
  '房东不退押金怎么办？',
  '离婚时房子怎么分割？',
  '高空抛物找不到人谁赔？',
  '民法典第五百七十七条',
  '公司股东不出资要承担什么责任？'
]

// 精排后 score 是 logit（可负），直接按最大值取比例会让所有条都变成 0；
// 这里在当前结果集内做 min-max 归一，条形只表达「本批次里的相对强弱」。
const scoreRange = computed(() => {
  const scores = (diag.value?.hits || []).map(h => h.score)
  if (!scores.length) return { min: 0, span: 1 }
  const min = Math.min(...scores)
  const span = Math.max(...scores) - min
  return { min, span: span || 1 }
})

function barPct(score) {
  const { min, span } = scoreRange.value
  return Math.min(100, Math.max(2, ((score - min) / span) * 100))
}

// id 形如《劳动合同法》#第12条：法名与条号分开渲染，窄列也能读
function articleLaw(id) {
  const m = /^《([^》]*)》/.exec(String(id || ''))
  return m ? `《${m[1]}》` : '—'
}
function articleNo(id) {
  const s = String(id || '')
  return s.includes('#') ? s.slice(s.indexOf('#') + 1) : s
}

// 编先验条形以最高分为基准；domains 已按强度降序
const domainTop = computed(() => diag.value?.intent?.domains?.[0]?.score || 1)

const chapterScores = computed(() => {
  const cs = diag.value?.intent?.chapter_scores || {}
  return (diag.value?.intent?.chapters || []).map(name => ({ name, score: cs[name] }))
})

async function run() {
  const q = query.value.trim()
  if (!q || !validK.value || loading.value) return
  loading.value = true
  submitted.value = { query: q, topK: topK.value }
  err.value = ''
  diag.value = null
  try {
    diag.value = await api.retrieval(q, topK.value)
  } catch (e) {
    err.value = e.message || '检索未完成'
  } finally {
    loading.value = false
  }
}

async function openArticle(id) {
  const request = ++detailRequest
  detailId.value = id
  detail.value = null
  detailErr.value = ''
  if (!dialog.value.open) dialog.value.showModal()
  try {
    const data = await api.article(id)
    if (request !== detailRequest) return
    if (data?.id !== id) throw new Error('返回的条号与所选条文不一致。')
    detail.value = data
  } catch (e) {
    if (request === detailRequest) detailErr.value = e.message || '条文读取失败'
  }
}

function closeArticle() {
  detailRequest++
  dialog.value.close()
}
onBeforeUnmount(() => { detailRequest++ })
</script>

<template>
  <form class="card retrieval-form" @submit.prevent="run">
    <div class="inputs">
      <label>检索查询
        <input id="rt-q" v-model="query" class="input" type="search" :disabled="loading" required />
      </label>
      <label>条数上限 Top-K
        <input id="rt-k" v-model.number="topK" type="number" min="3" max="30" step="1" required
          class="input" :disabled="loading" :aria-invalid="!validK" :aria-describedby="validK ? undefined : 'k-error'" />
      </label>
      <button class="btn primary" :disabled="loading || !query.trim() || !validK" type="submit">
        {{ loading ? '检索中…' : '执行检索' }}
      </button>
    </div>
    <p v-if="!validK" id="k-error" class="field-hint err-text" role="alert">条数上限须为 3 到 30 之间的整数。</p>
    <div class="examples">
      <div class="chip-list" role="group" aria-label="填入示例">
        <button v-for="ex in examples" :key="ex" type="button" class="chip" :disabled="loading" @click="query = ex">{{ ex }}</button>
      </div>
      <button v-if="auth.has('admin.bench')" type="button" class="btn sm" :disabled="loading || !query.trim()" @click="toBench">
        {{ session?.bench ? '带回单次作答' : '用此题作答' }}
      </button>
    </div>
    <div v-if="err" class="state-err" role="alert">检索失败 · {{ err }}</div>
    <p v-if="loading" class="small muted" role="status">正在分析问题并查找法条…</p>
    <p v-else-if="diag && changed" class="banner info" role="status">
      输入已修改。下方仍为「{{ submitted.query }}」的结果，条数上限 {{ submitted.topK }}。
    </p>
  </form>

  <template v-if="diag">
    <details v-if="diag.intent" class="card interpretation">
      <summary>查询理解
        <span>{{ [diag.intent.domains?.[0]?.name, diag.intent.chapters?.[0]].filter(Boolean).join(' · ') || '未识别出编章' }}</span>
      </summary>
      <div class="card-body">
        <div class="split even">
          <!-- 左：编先验 -->
          <div>
            <div class="card-sub">编先验（软加权）</div>
            <!-- 「未识别出案由」不等于「只走向量/词法召回」：章级线索仍会加权
                 （`hybrid._prior` 只看 `intent.chapters`，与 `domains` 无关），
                 向量通道也可能被配置关掉。旧文案把三件事混成一句，
                 与后端真实行为不符（2026-12-15 统一口径）。 -->
            <div v-if="!diag.intent.domains.length" class="empty sm">
              {{ (diag.intent.chapters || []).length
                ? '未定到编，仅按章级线索加权（见下方章线索）。'
                : '未识别出编与章，本次不加任何先验加权。' }}
            </div>
            <div v-else>
              <div v-for="d in diag.intent.domains" :key="d.name" class="meter-row">
                <div class="meter-head">
                  <span class="small strong">{{ d.name }}</span>
                  <span class="small mono dim">{{ d.score }}</span>
                </div>
                <div class="meter">
                  <div class="bar-track">
                    <div class="bar-fill" :style="{ width: Math.min(100, (d.score / domainTop) * 100) + '%' }"></div>
                  </div>
                  <span class="val">{{ fmtPct(d.score / domainTop) }}</span>
                </div>
              </div>
              <div class="divider"></div>
              <div class="kv">
                <span class="k">先验置信度</span><span class="v mono">{{ diag.intent.confidence }}</span>
                <span class="k">显式条号</span>
                <span class="v mono">{{ (diag.intent.explicit_articles || []).join(', ') || '无' }}</span>
                <span class="k">程序法信号</span>
                <span class="v" :class="diag.intent.procedural ? 'warn-text' : ''">
                  {{ diag.intent.procedural ? '有（可能超范围）' : '无' }}
                </span>
              </div>
            </div>
          </div>

          <!-- 右：章级线索 -->
          <div>
            <div class="card-sub">章级线索</div>
            <div v-if="!chapterScores.length" class="empty sm">本次未命中任何章。</div>
            <template v-else>
              <div v-for="c in chapterScores" :key="c.name" class="meter-row">
                <div class="meter-head">
                  <span class="small"><span class="tag info">{{ c.name }}</span></span>
                  <span class="small mono dim">{{ c.score }}</span>
                </div>
                <div class="meter">
                  <div class="bar-track">
                    <div
                      class="bar-fill"
                      :style="{ width: Math.min(100, (c.score / (chapterScores[0].score || 1)) * 100) + '%' }"
                    ></div>
                  </div>
                  <span class="val">{{ c.score }}</span>
                </div>
              </div>
            </template>
            <div class="divider"></div>
            <div class="small dim" style="line-height: 1.9">
              章级线索用于调整检索权重，跨章结果仍可入选。
            </div>
          </div>
        </div>
      </div>
    </details>

    <section class="card results">
      <header>
        <h2>检索结果 · {{ diag.hits.length }} 条</h2>
        <span class="small dim">得分条按本次最低与最高分缩放，仅供本次比较</span>
      </header>
      <p v-if="!diag.hits.length" class="empty sm">未找到相关条文。请补充关键词或调大条数上限。</p>
      <ol v-else>
        <li v-for="h in diag.hits" :key="h.id">
          <div class="hit">
            <button type="button" class="hit-open" :aria-label="'查看' + h.id + '原文'" @click="openArticle(h.id)">
              <span class="rank">{{ h.rank }}</span>
              <span class="hit-text">
                <strong>{{ articleLaw(h.id) }}{{ articleNo(h.id) }}</strong>
                <span v-if="h.part || h.chapter" class="small dim">{{ [h.part, h.chapter].filter(Boolean).join(' / ') }}</span>
                <span v-if="h.text" class="snippet">{{ h.text }}</span>
              </span>
            </button>
            <div class="metrics">
              <span class="tag neutral">{{ h.source }}</span>
              <div class="meter">
                <div class="bar-track"><div class="bar-fill" :style="{ width: barPct(h.score) + '%' }"></div></div>
                <span class="val">{{ h.score.toFixed(4) }}</span>
              </div>
            </div>
          </div>
          <details v-if="h.features && Object.keys(h.features).length" class="hit-features">
            <summary>查看检索特征</summary>
            <pre class="pre">{{ JSON.stringify(h.features, null, 2) }}</pre>
          </details>
        </li>
      </ol>
    </section>
  </template>

  <dialog ref="dialog" class="drawer retrieval-article" aria-modal="true" :aria-label="'条文 ' + detailId"
    @cancel.prevent="closeArticle" @click.self="closeArticle">
    <div class="dh">
      <div>
        <strong>{{ detailId.replace('#', '') }}</strong>
        <p v-if="detail" class="small dim">{{ [detail.part, detail.chapter, detail.section].filter(Boolean).join(' / ') }}</p>
      </div>
      <button type="button" class="btn sm" autofocus @click="closeArticle">关闭</button>
    </div>
    <div v-if="detail" class="db" tabindex="0" aria-label="条文原文与效力信息">
      <div class="law-text">{{ detail.text }}</div>
      <div class="divider"></div>
      <div class="kv">
        <span class="k">法律</span><span class="v">{{ detail.law || detail.law_abbr }}</span>
        <span class="k">条号</span><span class="v">{{ detail.article_no_cn }}（{{ detail.article_no }}）</span>
        <span class="k">字数</span><span class="v">{{ detail.char_len }}</span>
        <span class="k">效力</span><span class="v">{{ detail.status }} · {{ detail.effective_date }}</span>
        <span class="k">来源文件</span><span class="v mono small">{{ detail.source_file }}</span>
      </div>
    </div>
    <div v-else-if="detailErr" class="db state-err" role="alert">
      条文读取失败 · {{ detailErr }}
      <button type="button" class="btn sm" @click="openArticle(detailId)">重试</button>
    </div>
    <div v-else class="db muted" role="status">正在读取法条原文…</div>
  </dialog>
</template>

<style scoped>
.inputs { display: grid; grid-template-columns: minmax(0, 1fr) 122px auto; align-items: end; gap: 12px; }
.inputs label { display: grid; gap: 6px; font-size: 14px; }
.inputs .btn { min-height: 42px; }
.examples, .results header { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; }
.examples { margin-top: 16px; }
.chip-list { flex: 1 1 580px; }
.chip { min-height: 32px; padding: 6px 12px; font-size: 13px; text-align: left; }
.retrieval-form :is(.banner, .state-err, p) { margin-top: 12px; }
.interpretation { padding-block: 0; }
summary { cursor: pointer; color: var(--accent); }
.interpretation > summary { padding: 16px 0; color: var(--text); }
.interpretation > summary span { margin-left: 10px; color: var(--dim); font-size: 14px; }
.interpretation .card-body { padding: 6px 0 20px; }
.interpretation .tag { white-space: normal; }
.results h2 { font-size: 18px; font-weight: 500; }
.results ol { margin-top: 12px; list-style: none; }
.results li { padding: 10px 0; }
.results li + li { border-top: 1px solid var(--line-soft); }
.hit { display: grid; align-items: center; grid-template-columns: minmax(0, 1fr) 180px; gap: 8px 24px; }
.hit-open { display: grid; grid-template-columns: 26px minmax(0, 1fr); gap: 12px; align-items: start; text-align: left; background: transparent; color: var(--text); padding: 8px 0; border: 0; cursor: pointer; font: inherit; }
.hit-open strong { font-weight: 550; color: var(--accent); }
.hit-open:hover strong { text-decoration: underline; text-underline-offset: 3px; }
.hit-open .rank { font-size: 13px; color: var(--dim); line-height: 26px; border-radius: 50%; background: var(--panel-2); text-align: center; }
.hit-text .small { margin-left: 10px; }
.snippet { display: -webkit-box; overflow: hidden; -webkit-box-orient: vertical; -webkit-line-clamp: 2; line-clamp: 2; font-size: 14px; margin-top: 4px; }
.metrics { display: grid; gap: 6px; justify-items: start; min-width: 0; }
.metrics .tag { white-space: normal; overflow-wrap: anywhere; max-width: 100%; }
.metrics .meter { width: 100%; }
.hit-features { margin-left: 38px; font-size: 13px; }
.hit-features summary { width: fit-content; padding: 6px 0; }
.retrieval-article:not([open]) { display: none; }
.retrieval-article { margin: 0 0 0 auto; min-height: 100dvh; max-height: 100dvh; max-width: 100%; padding: 0; border: 0; color: var(--text); }
.retrieval-article::backdrop { background: var(--mask); }
.retrieval-article .dh { overflow-wrap: anywhere; }
.retrieval-article .db { overscroll-behavior: contain; }
.retrieval-article .law-text { white-space: pre-wrap; }
@media (max-width: 720px) {
  .inputs { grid-template-columns: minmax(0, 1fr) auto; }
  .inputs label:first-child { grid-column: 1 / -1; }
  .inputs .input { font-size: 16px; }
  .hit { grid-template-columns: minmax(0, 1fr); }
  .hit-text .small { display: block; margin: 2px 0; }
  .metrics { display: flex; margin-left: 38px; flex-wrap: wrap; align-items: center; }
  .metrics .meter { flex: 1 0 105px; }
  .retrieval-article { inset: auto 0 0; width: 100%; min-height: 0; height: 85dvh; border-radius: 20px 20px 0 0; }
}
</style>
