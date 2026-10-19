<script setup>
import { onMounted, ref, watch } from 'vue'
import { api } from '../api'

const q = ref('')
const part = ref('')
const page = ref(1)
const size = 20
const data = ref({ total: 0, items: [] })
const parts = ref([])
const loading = ref(false)
const detail = ref(null)
const err = ref('')

async function load() {
  loading.value = true
  err.value = ''
  try {
    data.value = await api.articles({ q: q.value, part: part.value, page: page.value, size })
  } catch (e) {
    err.value = e.message
  } finally {
    loading.value = false
  }
}

async function open(id) {
  try { detail.value = await api.article(id) } catch (e) { err.value = e.message }
}

let timer = null
watch(q, () => {
  clearTimeout(timer)
  timer = setTimeout(() => { page.value = 1; load() }, 300)
})
watch(part, () => { page.value = 1; load() })

onMounted(async () => {
  try { parts.value = await api.parts() } catch (e) { err.value = e.message }
  load()
})
</script>

<template>
  <div class="card">
    <div class="row wrap">
      <div style="flex: 1; min-width: 240px">
        <label class="field">全文 / 条号检索</label>
        <input v-model="q" class="input" placeholder="例如：定金、第五百七十七条、押金" />
      </div>
      <div style="width: 190px">
        <label class="field">按编筛选</label>
        <select v-model="part" class="select">
          <option value="">全部（{{ data.total }}）</option>
          <option v-for="p in parts" :key="p.name" :value="p.name">{{ p.name }}（{{ p.count }}）</option>
        </select>
      </div>
    </div>
  </div>

  <div class="card tight" style="margin-top: 14px">
    <div class="card-head">
      条文列表
      <span class="hint">{{ data.total }} 条 · 第 {{ page }} 页</span>
    </div>
    <div v-if="err" class="empty">{{ err }}</div>
    <table v-else class="table">
      <thead>
        <tr>
          <th style="width: 150px">条号</th>
          <th style="width: 120px">所属编</th>
          <th>内容</th>
          <th style="width: 90px" class="num">字数</th>
          <th style="width: 90px">状态</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="a in data.items" :key="a.id" style="cursor: pointer" @click="open(a.id)">
          <td class="strong mono">{{ a.id.replace('《民法典》#', '') }}</td>
          <td class="small">{{ a.part }}</td>
          <td class="small">
            <div style="color: var(--text)">{{ a.chapter }}</div>
            <div class="dim" style="margin-top: 2px">{{ a.snippet }}…</div>
          </td>
          <td class="num mono">{{ a.char_len }}</td>
          <td><span class="tag ok">{{ a.status }}</span></td>
        </tr>
      </tbody>
    </table>
    <div v-if="!loading && !data.items.length" class="empty">没有匹配的条文</div>
    <div class="pager">
      <span>共 {{ data.total }} 条</span>
      <button class="btn sm" :disabled="page <= 1" @click="page--; load()">上一页</button>
      <span class="mono">{{ page }} / {{ Math.max(1, Math.ceil(data.total / size)) }}</span>
      <button class="btn sm" :disabled="page >= Math.ceil(data.total / size)" @click="page++; load()">下一页</button>
    </div>
  </div>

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
      <div class="answer">{{ detail.text }}</div>
      <div class="divider"></div>
      <div class="kv">
        <span class="k">条号</span><span class="v mono">{{ detail.article_no_cn }}（{{ detail.article_no }}）</span>
        <span class="k">字数</span><span class="v mono">{{ detail.char_len }}</span>
        <span class="k">效力</span><span class="v">{{ detail.status }} · {{ detail.effective_date }}</span>
        <span class="k">来源</span><span class="v mono">{{ detail.source_file }}</span>
      </div>
    </div>
  </div>
</template>
