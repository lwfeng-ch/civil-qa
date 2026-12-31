<script setup>
import { ref } from 'vue'
import { evaluation as api } from '../api'
import { categoryLabel } from '../evalState.mjs'

const props = defineProps({ sets: Array, activeSet: String, locked: Boolean })
const importing = ref(!props.sets?.length)
const emit = defineEmits(['choose', 'refresh'])
const file = ref(null), preview = ref(null), pending = ref(false), issues = ref([]), error = ref(''), note = ref('')
const dialog = ref(), selected = ref(null), input = ref()
async function action(fn) {
  if (pending.value) return
  pending.value = true
  error.value = note.value = ''
  issues.value = []
  try { await fn() } catch (e) { error.value = e.message; issues.value = e.detail?.errors || [] }
  finally { pending.value = false }
}
function inspect(e) {
  file.value = e.target.files?.[0]
  preview.value = null
  if (file.value) action(async () => { preview.value = await api.upload(file.value) })
}
function save() {
  action(async () => {
    const result = await api.upload(file.value, preview.value.preview_token)
    note.value = `已导入 ${result.name}，共 ${result.count} 题。`
    preview.value = file.value = null
    input.value.value = ''
    emit('refresh')
  })
}
function remove(set) {
  if (!confirm(`移除「${set.name}」？已创建批次、报告和快照仍可回看。`)) return
  action(async () => { await api.remove(set.id); note.value = '已移除测试集。'; emit('refresh') })
}
const pageError = ref('')
function show(set, offset = 0) {
  action(async () => {
    const paging = dialog.value.open
    pageError.value = ''
    try {
      const data = await api.get(`sets/${set.id}?offset=${offset}`)
      if (paging && !dialog.value.open) return
      selected.value = { ...data, offset }
      if (!paging) dialog.value.showModal()
    } catch (e) {
      if (!paging) throw e
      pageError.value = e.message
    }
  })
}
</script>

<template>
  <section class="ev-panel">
    <header class="dataset-head">
      <h3>可用测试集</h3>
      <button class="btn" type="button" :disabled="pending" :aria-expanded="importing" aria-controls="ev-import" @click="importing = !importing">
        {{ importing ? '收起导入' : '导入测试集' }}
      </button>
    </header>
    <p v-if="!sets.length" class="ev-hint">暂无测试集，请先导入题目。</p>
    <ul v-else class="sets">
      <li v-for="set in sets" :key="set.id">
        <div>
          <strong>{{ set.name }}</strong>　<span>{{ set.count }} 题</span>
          <small>{{ set.filename }} · {{ set.created_at ? new Date(set.created_at * 1000).toLocaleString() : '内置' }}</small>
        </div>
        <div class="ev-line">
          <button class="btn primary" :disabled="locked && activeSet !== set.id" @click="emit('choose', set)">
            {{ activeSet === set.id ? '查看进度' : '去跑批' }}
          </button>
          <button class="btn" :disabled="pending" @click="show(set)">预览</button>
          <button v-if="set.source !== 'builtin'" class="btn ghost" :disabled="pending || activeSet === set.id" @click="remove(set)">移除</button>
        </div>
      </li>
    </ul>
    <p v-if="pending" role="status">正在处理…</p>
    <p v-if="error" class="ev-error" role="alert">{{ error }}</p>
    <ul v-if="issues.length" class="ev-issues"><li v-for="(issue, i) in issues" :key="i">第 {{ issue.row }} 行 · {{ issue.column }} — {{ issue.reason }}</li></ul>
    <p v-if="note" role="status">{{ note }}</p>
  </section>
  <section :hidden="!importing" id="ev-import" class="ev-panel">
    <header class="dataset-head"><h3>导入测试集</h3><a class="btn" :href="api.template" download>下载 CSV 模板</a></header>
    <p>支持 UTF-8 CSV 和 XLSX，每份最多 500 题、5 MB。整份校验通过后再确认导入。</p>
    <p class="ev-hint">类别可填单条适用、跨条综合、多轮追问、超范围拒答、对抗纠错。多轮按「第1轮：… ｜ 第2轮：…」填写。标准条号示例为《民法典》#第19条。</p>
    <label class="ev-upload">
      <strong>选择本地测试集</strong>
      <input ref="input" type="file" accept=".csv,.xlsx" aria-label="选择测试集文件" :disabled="pending" @change="inspect">
      <small>选择后自动预览，点击「确认导入」才会保存。旧版 .xls 请先另存为 .xlsx。</small>
    </label>
    <template v-if="preview">
      <p>{{ preview.filename }} · {{ preview.count }} 题校验通过，预览前 {{ preview.preview.length }} 题</p>
      <div class="ev-scroll"><table><thead><tr><th>题号</th><th>题型</th><th>问题</th></tr></thead><tbody>
        <tr v-for="item in preview.preview" :key="item.id"><td>{{ item.id }}</td><td>{{ categoryLabel(item.category, item.turns?.length) }}</td><td>{{ item.turns?.join(' ｜ ') || item.question }}</td></tr>
      </tbody></table></div>
      <button class="btn primary" :disabled="pending" @click="save">确认导入</button>
    </template>
  </section>
  <dialog ref="dialog" aria-label="题集预览">
    <template v-if="selected">
      <div class="ev-line"><h3>{{ selected.set.name }} · {{ selected.total }} 题</h3><button class="btn" @click="dialog.close()">关闭</button></div>
      <p v-if="pageError" class="ev-error" role="alert">翻页失败，仍显示当前页。{{ pageError }} 请再次点击翻页重试。</p>
      <details v-for="item in selected.items" :key="item.id"><summary>{{ item.id }} · {{ item.question }}</summary>
        <p>{{ item.turns?.join(' ｜ ') }}</p><p>标准回答　{{ item.standard_answer?.join('；') || '—' }}</p><p>标准条号　{{ item.gold_articles?.join('、') || '—' }}</p>
        <p>必含要点　{{ item.key_points?.join('；') || '—' }}</p><p>禁止出现　{{ item.must_not?.join('；') || '—' }}</p>
      </details>
      <div class="ev-line"><button class="btn" :disabled="pending || !selected.offset" @click="show(selected.set, selected.offset - 50)">上一页</button><button class="btn" :disabled="pending || selected.offset + 50 >= selected.total" @click="show(selected.set, selected.offset + 50)">下一页</button></div>
    </template>
  </dialog>
</template>

<style scoped>
.dataset-head, .sets li { display:flex; align-items:center; justify-content:space-between; gap:8px 20px; flex-wrap:wrap }
.dataset-head h3 { margin:0; font-weight:500 }
.sets { list-style:none; margin:12px 0 0 }
.sets li { padding:14px 16px; border-radius:16px; background:var(--panel-2) }
.sets li + li { margin-top:10px }
.sets strong { font-size:16px; font-weight:550 }
.sets small { display:block; margin-top:4px }
.sets .ev-line { margin:0; gap:6px }
.sets button { padding-inline:14px }
@media (max-width:540px) {
  .sets li { padding:12px }
  .sets button { padding-inline:11px }
  .dataset-head h3 { font-size:17px }
}
</style>
