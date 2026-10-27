<script setup>
import { ref, computed, onMounted } from 'vue'
import { api } from '../api'

const query = ref('房东不退押金怎么办？')
const topK = ref(10)
const diag = ref(null)
const loading = ref(false)
const err = ref('')
const detail = ref(null)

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

async function run() {
  if (!query.value.trim()) return
  loading.value = true
  err.value = ''
  try {
    diag.value = await api.retrieval(query.value.trim(), topK.value)
  } catch (e) {
    err.value = e.message
  } finally {
    loading.value = false
  }
}

async function openArticle(id) {
  try { detail.value = await api.article(id) } catch (e) { err.value = e.message }
}

onMounted(run)
</script>

<template>
  <div class="card">
    <div class="row wrap">
      <div style="flex: 1; min-width: 260px">
        <label class="field">检索查询</label>
        <input v-model="query" class="input" @keydown.enter="run" />
      </div>
      <div style="width: 110px">
        <label class="field">Top-K</label>
        <input v-model.number="topK" type="number" min="3" max="30" class="input" />
      </div>
      <button class="btn primary" style="align-self: flex-end" :disabled="loading" @click="run">
        {{ loading ? '检索中…' : '执行检索' }}
      </button>
    </div>
    <div class="chip-list" style="margin-top: 10px">
      <span v-for="ex in examples" :key="ex" class="chip" @click="query = ex; run()">{{ ex }}</span>
    </div>
    <div v-if="err" class="small" style="color: var(--bad); margin-top: 10px">{{ err }}</div>
  </div>

  <template v-if="diag">
    <div class="split" style="margin-top: 14px">
      <div class="card tight">
        <div class="card-head">编章先验 <span class="hint">软加权，非硬过滤</span></div>
        <div class="card-body">
          <div v-if="!diag.intent.domains.length" class="small dim">未识别出案由，仅走向量/词法召回</div>
          <div v-for="d in diag.intent.domains" :key="d.name" style="margin-bottom: 10px">
            <div class="row" style="justify-content: space-between">
              <span class="small" style="color: var(--text)">{{ d.name }}</span>
              <span class="small mono dim">{{ d.score }}</span>
            </div>
            <div class="bar-track" style="margin-top: 3px">
              <div class="bar-fill" :style="{ width: Math.min(100, d.score / (diag.intent.domains[0].score || 1) * 100) + '%' }"></div>
            </div>
          </div>
          <div class="divider"></div>
          <div class="kv">
            <span class="k">先验置信度</span><span class="v mono">{{ diag.intent.confidence }}</span>
            <span class="k">显式条号</span><span class="v mono">{{ (diag.intent.explicit_articles || []).join(', ') || '无' }}</span>
            <span class="k">程序法信号</span><span class="v">{{ diag.intent.procedural ? '有（可能超范围）' : '无' }}</span>
          </div>
        </div>
      </div>

      <div class="card tight">
        <div class="card-head">章级线索 <span class="hint">命中后 ×1.12</span></div>
        <div class="card-body">
          <div v-if="!diag.intent.chapters?.length" class="small dim">无</div>
          <div v-else class="chip-list">
            <span v-for="c in diag.intent.chapters" :key="c" class="tag info">{{ c }}</span>
          </div>
          <div class="divider"></div>
          <div class="small dim" style="line-height: 1.9">
            编的粒度不够细：同一编内「租赁合同」与「融资租赁合同」措辞高度相似。
            章级线索只用于加权，不做过滤——跨章问题一旦硬过滤就会漏召回。
          </div>
        </div>
      </div>
    </div>

    <div class="card tight" style="margin-top: 14px">
      <div class="card-head">召回明细 <span class="hint">RRF 融合 + 元数据先验，点击查看原文</span></div>
      <table class="table">
        <thead>
          <tr>
            <th style="width: 44px">#</th>
            <th>条文</th>
            <th style="width: 140px">得分</th>
            <th style="width: 90px">来源</th>
            <th>编 / 章</th>
            <th style="width: 190px">特征</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="h in diag.hits" :key="h.id" style="cursor: pointer" @click="openArticle(h.id)">
            <td class="mono dim">{{ h.rank }}</td>
            <td class="strong">{{ h.id }}</td>
            <td>
              <div class="row" style="gap: 8px">
                <div class="bar-track" style="flex: 1"><div class="bar-fill" :style="{ width: barPct(h.score) + '%' }"></div></div>
                <span class="mono small dim" style="width: 58px; text-align: right">{{ h.score.toFixed(4) }}</span>
              </div>
            </td>
            <td><span class="tag" :class="h.source === 'article_no' ? 'accent' : 'neutral'">{{ h.source }}</span></td>
            <td class="small">{{ h.part }}<span class="dim"> / {{ h.chapter }}</span></td>
            <td class="mono dim json" :title="JSON.stringify(h.features)">{{ JSON.stringify(h.features) }}</td>
          </tr>
        </tbody>
      </table>
      <div v-if="!diag.hits.length" class="empty">没有召回结果</div>
    </div>
  </template>

  <div v-if="detail" class="drawer-mask" @click="detail = null"></div>
  <div v-if="detail" class="drawer">
    <div class="dh">
      <div>
        <div style="font-size: 14px; font-weight: 600">{{ detail.id }}</div>
        <div class="small dim">{{ detail.part }} / {{ detail.chapter }} / {{ detail.section }}</div>
      </div>
      <button class="btn sm ghost" @click="detail = null">关闭</button>
    </div>
    <div class="db">
      <div class="answer" style="font-size: 14px">{{ detail.text }}</div>
      <div class="divider"></div>
      <div class="kv">
        <span class="k">条号</span><span class="v mono">{{ detail.article_no_cn }}</span>
        <span class="k">字数</span><span class="v mono">{{ detail.char_len }}</span>
        <span class="k">效力</span><span class="v">{{ detail.status }} · {{ detail.effective_date }}</span>
        <span class="k">来源文件</span><span class="v mono">{{ detail.source_file }}</span>
      </div>
    </div>
  </div>
</template>
