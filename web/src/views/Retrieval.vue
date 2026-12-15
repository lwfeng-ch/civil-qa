<script setup>
/**
 * 检索调试。
 *
 * 信息层级（改造前「编章先验」与「章级线索」是两张并列小卡：一张只有三五条条形，
 * 一张只有几个 tag，各自都撑不起一张卡，读者还要来回看才知道它们在说同一件事）：
 *   ① 输入卡：查询 + Top-K + 示例 chip；
 *   ② 一张「查询理解」卡，左栏编先验（软加权），右栏章级线索（×1.12）+ 口径说明；
 *   ③ 召回明细表：得分条 + 来源 tag + 特征折叠进 title，宽表走 .table-scroll 兜底；
 *   ④ 点行开抽屉看原文，抽屉头部给「编 / 章 / 节」的层级路径。
 */
import { ref, computed, onMounted } from 'vue'
import { api, fmtPct } from '../api'

const query = ref('房东不退押金怎么办？')
const topK = ref(10)
const diag = ref(null)
const loading = ref(false)
const err = ref('')
const detail = ref(null)
const detailErr = ref('')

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
  if (!query.value.trim() || loading.value) return
  loading.value = true
  err.value = ''
  try {
    diag.value = await api.retrieval(query.value.trim(), topK.value)
  } catch (e) {
    err.value = e.message
    diag.value = null
  } finally {
    loading.value = false
  }
}

async function openArticle(id) {
  detailErr.value = ''
  try {
    detail.value = await api.article(id)
  } catch (e) {
    detailErr.value = e.message
  }
}

onMounted(run)
</script>

<template>
  <!-- ① 输入卡 -->
  <div class="card">
    <div class="row wrap" style="align-items: flex-end">
      <div style="flex: 1 1 260px; min-width: 0">
        <label class="field" for="rt-q">检索查询</label>
        <input id="rt-q" v-model="query" class="input" @keydown.enter="run" />
      </div>
      <div style="flex: 0 0 auto; width: 110px">
        <label class="field" for="rt-k">Top-K</label>
        <input id="rt-k" v-model.number="topK" type="number" min="3" max="30" class="input" />
      </div>
      <button class="btn primary" :disabled="loading || !query.trim()" @click="run">
        {{ loading ? '检索中…' : '执行检索' }}
      </button>
    </div>

    <div class="chip-list" style="margin-top: var(--sp-2)">
      <button v-for="ex in examples" :key="ex" class="chip" @click="query = ex; run()">{{ ex }}</button>
    </div>

    <div v-if="err" class="state-err" role="alert" style="margin-top: var(--sp-3)">
      <span class="strong">检索失败</span>
      <span class="small">{{ err }}</span>
    </div>
  </div>

  <div v-if="loading && !diag" class="card" style="margin-top: var(--sp-3)">
    <div class="empty sm">正在做查询理解与召回…</div>
  </div>

  <template v-if="diag">
    <!-- ② 查询理解：先验与章线索是同一件事的两半，合成一张卡 -->
    <div class="card tight" style="margin-top: var(--sp-3)">
      <div class="card-head">
        查询理解
        <span class="hint">编码先验 · 章级线索 · 只加权不过滤</span>
      </div>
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
            <div class="card-sub">章级线索（命中后 ×1.12）</div>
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
              编的粒度不够细：同一编内「租赁合同」与「融资租赁合同」措辞高度相似。
              章级线索只用于加权，不做过滤——跨章问题一旦硬过滤就会漏召回。
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- ③ 召回明细 -->
    <div class="card tight" style="margin-top: var(--sp-3)">
      <div class="card-head">
        召回明细
        <span class="hint">{{ diag.hits.length }} 条 · RRF 融合 + 元数据先验 · 点行看原文</span>
      </div>
      <div v-if="!diag.hits.length" class="empty">
        这次查询没有召回任何条文。把问题写得更具体一点，或调大 Top-K 再看。
      </div>
      <div v-else class="table-scroll">
        <table class="table">
          <caption>得分条按本批次最大值归一，只表示相对强弱，不跨批次可比</caption>
          <thead>
            <tr>
              <th class="num" style="width: 46px">#</th>
              <th style="width: 150px">条文</th>
              <th style="width: 168px">得分</th>
              <th style="width: 96px">来源</th>
              <th>编 / 章</th>
              <th style="width: 96px">特征</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="h in diag.hits"
              :key="h.id"
              class="rowlink"
              tabindex="0"
              @click="openArticle(h.id)"
              @keydown.enter="openArticle(h.id)"
            >
              <td class="num mono dim">{{ h.rank }}</td>
              <!-- id 形如《劳动合同法》#第12条：拆成「法名」+「条号」两段读，
                   不再假设所有命中都来自民法典（语料里有 20+ 部单行法）。 -->
              <td class="strong small">
                <div class="mono">{{ articleLaw(h.id) }}</div>
                <div class="mono">{{ articleNo(h.id) }}</div>
              </td>
              <td>
                <div class="meter">
                  <div class="bar-track">
                    <div class="bar-fill" :style="{ width: barPct(h.score) + '%' }"></div>
                  </div>
                  <span class="val">{{ h.score.toFixed(4) }}</span>
                </div>
              </td>
              <td>
                <span class="tag" :class="h.source === 'article_no' ? 'accent' : 'neutral'">{{ h.source }}</span>
              </td>
              <td class="small">
                <template v-if="h.part">{{ h.part }}<span class="dim"> / </span></template>{{ h.chapter || '—' }}
              </td>
              <td class="mono xsmall dim" :title="JSON.stringify(h.features, null, 2)">
                <span aria-hidden="true">悬停看</span>
                <span class="sr-only">特征明细：{{ JSON.stringify(h.features) }}</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </template>

  <!-- ④ 原文抽屉 -->
  <div v-if="detail" class="drawer-mask" @click="detail = null"></div>
  <div v-if="detail" class="drawer" role="dialog" aria-modal="true" :aria-label="`条文 ${detail.id}`">
    <div class="dh">
      <div style="min-width: 0">
        <div class="strong">《{{ detail.law || detail.law_abbr || '民法典' }}》{{ detail.article_no_cn }}</div>
        <!-- 面包屑式层级路径：编 / 章 / 节，一眼看出这条在法典里的位置 -->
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
      <button class="btn sm ghost" @click="detail = null">关闭</button>
    </div>
    <div class="db">
      <div class="answer">{{ detail.text }}</div>
      <div class="divider"></div>
      <div class="kv">
        <span class="k">条号</span><span class="v mono">{{ detail.article_no_cn }}（{{ detail.article_no }}）</span>
        <span class="k">字数</span><span class="v mono">{{ detail.char_len }}</span>
        <span class="k">效力</span><span class="v">{{ detail.status }} · {{ detail.effective_date }}</span>
        <span class="k">来源文件</span><span class="v mono small">{{ detail.source_file }}</span>
      </div>
    </div>
  </div>

  <div v-if="detailErr" class="state-err" role="alert" style="margin-top: var(--sp-3)">
    <span class="strong">条文读取失败</span>
    <span class="small">{{ detailErr }}</span>
  </div>
</template>

<style scoped>
/* 只做版式，零色值 */
.crumb-path {
  display: flex;
  align-items: center;
  gap: var(--sp-1);
  flex-wrap: wrap;
  margin-top: 4px;
  line-height: 1.7;
}
</style>
