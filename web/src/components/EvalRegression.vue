<script setup>
import { computed, nextTick, reactive, ref } from 'vue'
import { api } from '../api'
import { regressionBody } from '../feedbackState.mjs'
import { categoryLabel, codeLabel, percentage, runLabel } from '../evalState.mjs'

const props = defineProps({ item: { type: Object, required: true } })
const emit = defineEmits(['busy', 'created', 'stale'])
const linked = computed(() => props.item.regression)
const categories = ['single', 'cross', 'multi', 'refuse', 'adversarial']
const editor = ref(null)
const editing = ref(false)
const submitting = ref(false)
const error = ref('')
const draft = reactive({
  question: props.item.question || '', category: 'single',
  standard_answer: '', key_points: '', references: '', confirmed: false
})

function destination(batch) {
  const r = linked.value
  const query = { set: r.set_id, version: r.version, feedback: String(props.item.id) }
  if (batch) query.run = r.run_id
  return { path: '/admin/eval', query }
}
async function edit() {
  editing.value = true
  await nextTick()
  editor.value?.focus()
}
async function save() {
  if (submitting.value || linked.value) return
  error.value = ''
  submitting.value = true
  emit('busy', true)
  try {
    const body = regressionBody(draft, props.item.revision)
    const saved = await api.feedbackRegression(props.item.id, body)
    emit('created', saved)
  } catch (e) {
    if (e.status === 409) emit('stale', e.message)
    else error.value = e.message || '创建失败，请确认标注后重试。'
  } finally {
    submitting.value = false
    emit('busy', false)
  }
}
</script>

<template>
  <section class="regression" aria-label="开发回归">
    <h3>开发回归</h3>
    <template v-if="linked">
      <p>{{ linked.name || '我的回归题集' }}　<span class="tag neutral">{{ linked.removed ? '题集已移除' : '已建题' }}</span></p>
      <div v-if="linked.run_id" class="outcome">
        <p>最近批次　{{ runLabel(linked.run_status) }} · {{ linked.driver === 'fake' ? '演示' : '模型' }} · {{ linked.run_id.slice(0, 8) }}</p>
        <dl v-if="linked.answer_status">
          <div><dt>本次复测</dt><dd>{{ codeLabel(linked.answer_status) }}</dd></div>
          <div><dt>综合判定</dt><dd>{{ linked.ok == null ? '待人工核' : linked.ok ? '合格' : '不合格' }}</dd></div>
          <div><dt>引用准确度</dt><dd>{{ percentage(linked.precision) }}</dd></div>
          <div><dt>引用覆盖度</dt><dd>{{ percentage(linked.recall) }}</dd></div>
        </dl>
        <p v-if="linked.answer_status" class="hint">综合判定按题集规则计算。引用准确度与覆盖度单独统计，法律适用仍需复核。</p>
      </div>
      <p v-else-if="!linked.removed" class="hint">已保存到你的测试集。前往评测选择方式，再手动开始跑批。</p>
      <div class="actions">
        <router-link v-if="!linked.removed" class="btn" :class="{ primary: !linked.run_id }" :to="destination(false)">前往评测</router-link>
        <router-link v-if="linked.run_id" class="btn primary" :to="destination(true)">查看复测</router-link>
      </div>
    </template>
    <template v-else-if="!editing">
      <p class="hint">补齐脱敏问题和参考依据，建立仅自己可用的单题测试集。</p>
      <button type="button" class="btn primary" :disabled="!item.question" @click="edit">创建回归题</button>
    </template>
    <form v-else @submit.prevent="save" @input="e => { if (e.target.type !== 'checkbox') draft.confirmed = false }">
      <fieldset :disabled="submitting">
        <label for="reg-type">类别</label>
        <select id="reg-type" v-model="draft.category" class="select" @change="draft.confirmed = false">
          <option v-for="cat in categories" :key="cat" :value="cat">{{ categoryLabel(cat, cat === 'multi') }}</option>
        </select>
        <label for="reg-question">脱敏问题</label>
        <p v-if="draft.category === 'multi'" class="hint">请按“第1轮：问题｜第2轮：追问”连续编号。</p>
        <textarea id="reg-question" ref="editor" v-model="draft.question" class="textarea" required rows="3" maxlength="6000"></textarea>
        <label for="reg-answer">标准回答</label>
        <textarea id="reg-answer" v-model="draft.standard_answer" class="textarea" required rows="3" maxlength="5000" placeholder="独立核实后填写正确回答"></textarea>
        <label for="reg-points">必含要点</label>
        <textarea id="reg-points" v-model="draft.key_points" class="textarea" required rows="2" maxlength="3000" placeholder="每行一个要点"></textarea>
        <label for="reg-refs">标准条号{{ draft.category === 'refuse' ? '（选填）' : '' }}</label>
        <textarea id="reg-refs" v-model="draft.references" class="textarea" :required="draft.category !== 'refuse'" rows="2" placeholder="《民法典》#第577条"></textarea>
        <small>每行一条，使用完整法名与数字条号。请单独核对原答复中的引文。</small>
        <label class="confirmation"><input v-model="draft.confirmed" type="checkbox" required>我已移除个人信息，核对标注并确认有权将此样本用于开发回归。</label>
        <p v-if="error" class="err-text" role="alert">{{ error }}</p>
        <div class="actions">
          <button class="btn primary" type="submit" :disabled="!draft.confirmed">{{ submitting ? '正在创建…' : '确认创建回归题' }}</button>
          <button class="btn" type="button" @click="editing = false">收起</button>
        </div>
      </fieldset>
    </form>
  </section>
</template>

<style scoped>
.regression { display:grid; gap:12px; padding:18px 0 0; border-top:1px solid var(--line); min-width:0 }
.regression h3 { font-size:16px }
.hint, small, dt { color:var(--muted); font-size:13px }
.regression > .btn { justify-self:start }
.outcome { display:grid; gap:10px; padding:14px; border-radius:10px; background:var(--panel-2) }
.actions { display:flex; flex-wrap:wrap; gap:9px }
dl { display:grid; grid-template-columns:repeat(auto-fit,minmax(104px,1fr)); gap:10px; margin:0 }
dd { margin:2px 0 0; font-weight:600 }
form, fieldset { min-width:0 }
fieldset { border:0; margin:0; padding:0; display:grid; gap:7px; grid-template-columns:minmax(0,1fr) }
fieldset label { margin-top:5px; font-weight:600 }
fieldset .confirmation { display:flex; align-items:flex-start; gap:9px; font-weight:400; line-height:1.6; margin-block:10px }
fieldset .confirmation input { margin:3px 0 0 }
fieldset textarea { min-height:72px }
</style>
