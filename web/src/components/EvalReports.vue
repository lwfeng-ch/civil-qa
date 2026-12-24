<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { evaluation as api } from '../api'
import { changeReport, percentage, runLabel } from '../evalState.mjs'
const props = defineProps({ run: Object, history: Array, busy: Boolean })
const emit = defineEmits(['select','resume','refresh'])
const report = ref(null), dialog = ref(), error = ref(''), options = ref(null), pending = ref(false)
const selected = ref(0), model = ref(''), url = ref(''), key = ref(''), save = ref(false), message = ref(''), failure = ref('')
const choice = computed(() => options.value?.choices[selected.value] || {source:'custom'})
const newKey = computed(() => ['custom','preset'].includes(choice.value.source))
const labels = { service:'服务模型', personal:'我的密钥', preset:'预设' }
const date = ts => new Date(ts * 1000).toLocaleString()
const batch = ref(null)
let generation = 0, reportRequest = 0
async function load() {
  const id = props.run?.id, request = ++reportRequest
  report.value = changeReport(report.value,id,null)
  error.value = ''
  if (!props.run?.report_ready) return
  try {
    const data = await api.get(`runs/${id}/report`)
    if (request === reportRequest && id === props.run?.id) report.value = changeReport(report.value,id,data)
  } catch (e) { if (request === reportRequest && id === props.run?.id) error.value = e.message }
}
function clear() { key.value = ''; save.value = false; message.value = failure.value = '' }
function invalidate() {
  generation++
  batch.value = options.value = null
  pending.value = false
  clear()
}
watch([() => props.run?.id, () => props.run?.report_ready], () => {
  invalidate()
  dialog.value?.close()
  load()
}, { immediate: true })
onBeforeUnmount(() => { reportRequest++; invalidate() })
watch(selected, clear)
async function open() {
  if (pending.value || !props.run?.report_ready) return
  const id = props.run.id, request = ++generation
  const current = () => generation === request && props.run?.id === id && props.run.report_ready
  clear(); pending.value = true
  try {
    const data = await api.get('analysis/options')
    if (!current()) return
    batch.value = id
    options.value = data
    selected.value = 0; model.value = url.value = ''
    dialog.value.showModal()
  } catch (e) { if (current()) error.value = e.message }
  finally { if (current()) pending.value = false }
}
function selection() {
  const {source, provider, model: name, binding_version} = choice.value
  if (source === 'custom') return { source, model:model.value.trim(), base_url:url.value.trim(), api_key:key.value }
  if (source === 'personal') return { source, provider, model:name, binding_version }
  if (source === 'preset') return { source, model:name, binding_version, api_key:key.value }
  return {source,binding_version}
}
async function send(test) {
  const id = batch.value, request = generation
  const current = () => request === generation && id && id === props.run?.id && props.run.report_ready && dialog.value?.open
  if (pending.value || !current()) return
  pending.value = true; message.value = failure.value = ''
  try {
    const target = selection()
    if (test) {
      await api.post('analysis/test',target)
      if (current()) message.value = '连接成功，未发送测试题，未保存密钥。'
      return
    }
    if (newKey.value && save.value) {
      const body = { selection:target, confirm_replace:false, expected_version:null }
      try { await api.post('analysis/keys',body) }
      catch (e) {
        if (!current()) return
        if (e.code !== 'confirm_replace') throw e
        if (!confirm(`确认覆盖已保存的 ${e.detail.previous.model}？\n原目标 ${e.detail.previous.base_url}\n新目标 ${e.detail.target}`)) return
        await api.post('analysis/keys',{ ...body, confirm_replace:true, expected_version:e.detail.previous.binding_version })
      }
      if (!current()) return
      message.value = '个人密钥已加密保存。'
    }
    await api.post(`runs/${id}/analysis`,{ selection:target })
    if (!current()) return
    await load()
    if (current()) message.value += '分析已追加到报告，原始评分保持不变。'
  } catch (e) {
    if (!current()) return
    failure.value = e.message
    if (e.code === 'binding_changed') {
      dialog.value.close()
      error.value = '模型目标已变化，请重新打开并确认。'
    }
  } finally {
    if (request === generation) { key.value = ''; pending.value = false }
  }
}
</script>
<template>
  <section class="ev-panel">
    <div class="ev-line"><h3>我的批次</h3><button class="btn" @click="emit('refresh')">刷新</button></div>
    <p v-if="!history.length">暂无历史批次。</p>
    <div v-else class="ev-scroll"><table><thead><tr><th>批次</th><th>开始时间</th><th>测试集</th><th>方式 / 模型</th><th>进度</th><th>验收通过率（分母）</th><th>状态</th><th>操作</th></tr></thead><tbody>
      <tr v-for="r in history" :key="r.id"><td :title="r.id">{{ r.id.slice(0,8) }}</td><td>{{ date(r.started_at) }}</td><td>{{ r.set_name }}</td><td>{{ r.mode }} · {{ r.driver === 'fake' ? '演示' : '真实' }} / {{ r.model }}</td><td>{{ r.done }}/{{ r.total }}</td><td>{{ percentage(r.completion_rate) }}（{{ r.completion_rate_denominator }}）</td><td>{{ runLabel(r.status) }}</td>
        <td><div class="ev-line"><button class="btn" @click="emit('select',r.id,1)">回看结果</button>
          <template v-if="r.report_ready"><button class="btn" @click="emit('select',r.id,3)">查看报告</button><a class="btn" :href="api.download(r.id)" download>下载 MD</a></template>
          <button v-else-if="['stopped','interrupted'].includes(r.status)" class="btn" :disabled="busy" @click="emit('resume',r)">{{ r.done === r.total ? '补报告' : '续跑' }}</button>
        </div></td></tr>
    </tbody></table></div>
  </section>
  <section v-if="run" class="ev-panel">
    <div class="ev-line"><h3>Markdown 报告</h3>
      <template v-if="run.report_ready"><a class="btn" :href="api.download(run.id,'md','base')" download>下载原始 MD</a>
        <a v-if="report?.analysis" class="btn" :href="api.download(run.id)" download>下载含分析版</a>
        <button class="btn primary" :disabled="pending" @click="open">模型分析</button></template>
    </div>
    <p v-if="error" role="alert" class="ev-error">{{ error }}</p>
    <p v-if="!run.report_ready">批次未完成，暂无报告。</p><pre class="ev-text" v-else-if="report">{{ report.markdown }}</pre>
  </section>
  <dialog ref="dialog" aria-label="模型分析" @close="!dialog.open && batch && invalidate()" @cancel="pending && $event.preventDefault()">
    <template v-if="options && batch === run?.id">
      <div class="ev-line"><h3>模型分析 · 仅供复盘</h3><button class="btn" :disabled="pending" @click="dialog.close()">关闭</button></div>
      <p>目标批次　{{ batch }} · {{ run.set_name }}</p>
      <label>分析模型<select class="select" v-model="selected" :disabled="pending">
        <option v-for="(item,index) in options.choices" :key="index" :value="index">{{ labels[item.source] }} · {{ item.model }} · {{ item.key_set ? '已配置' : '缺少凭据' }}</option>
        <option v-if="options.can_manage" :value="-1">自定义 HTTPS 模型</option>
      </select></label>
      <fieldset :disabled="pending">
        <template v-if="choice.source === 'custom'">
          <label>Base URL<input class="input" type="url" autocomplete="off" v-model="url" @input="key = ''" placeholder="HTTPS API 根地址"></label>
          <label>模型名称<input class="input" v-model="model" @input="key = ''"></label>
        </template>
        <template v-if="newKey"><label>API Key<input type="password" class="input" autocomplete="off" v-model="key"></label>
          <label v-if="options.can_use_personal && options.store_available"><input type="checkbox" v-model="save"> 分析前加密保存为我的密钥</label>
          <p v-else>密钥库不可用或无保存权限，仅限本次使用。</p>
        </template>
      </fieldset>
      <p>目标　{{ choice.base_url || url || '待填写' }} · {{ choice.model || model }}</p>
      <p>仅发送脱敏数值汇总和前 20 道失败或需复核的去重样例，含已剔除悬空引用的题目。每题最多 200 字问题、400 字回答，附状态、失败类型和引用剔除数。测试连接只发送固定提示。</p>
      <p v-if="!newKey && !choice.key_set">缺少已绑定的服务凭据。</p>
      <p v-if="message" role="status">{{ message }}</p><p v-if="failure" role="alert" class="ev-error">{{ failure }}</p>
      <div class="ev-line"><button v-if="options.can_manage" class="btn" :disabled="pending" @click="send(true)">测试连接</button>
        <button class="btn primary" :disabled="pending || (newKey ? !key : !choice.key_set)" @click="send(false)">{{ pending ? '处理中…' : failure ? '重新分析' : '确认发送并分析' }}</button>
        <a class="btn" :href="api.download(batch,'md','base')" download>下载原报告</a></div>
    </template>
  </dialog>
</template>
<style scoped>
fieldset { border:0; padding:0; margin:8px 0; min-width:0 }
label { display:grid; gap:6px; margin:8px 0 }
label:has([type=checkbox]) { display:block }
select,input { max-width:100% }
pre { max-height:60vh; overflow:auto }
</style>
