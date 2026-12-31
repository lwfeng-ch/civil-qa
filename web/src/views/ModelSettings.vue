<script setup>
/**
 * 模型与 API 配置。
 *
 * 设计取向（与后端 api/models.py 一一对应）：
 *   1. **密钥只写不读**：页面只显示「已配置 / 未配置」，后端永不回显明文。
 *   2. **双端校验**：上下文窗口上限在页面拦一次、后端 PUT 时再拦一次——前端能被绕过。
 *   3. 后端预设优先，本地试用建议只填表，按自定义模型校验。
 *   4. **区分「对话模型」与「向量模型」**：换向量模型会要求重建索引，不能混在下拉里。
 *
 * 样式取向（改造前这里自带一套 `.row/.lbl/.note` 与硬编码的亮色主题色，
 * 在暖墨底上对比度不达 AA，且与全站命名体系无关）：
 *   - 色值全部交给 `.ok-text/.warn-text/.err-text`，它们随主题切换；
 *   - 字段一律 `label.field` + `.input` 上下排，而不是 flex 横排拼「标签列」；
 *   - 密钥列表与向量模型列表改用 `.table`，列宽与数字对齐由表格体系负责；
 *   - 两条**约束性文案**（只写不读、换模型要重建索引）升格为 `.banner`，
 *     不再是一行 12px 灰字——它们是这个页面最容易被忽略、后果最重的两句话。
 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { api, fmtTime } from '../api'
import { useAuth } from '../useAuth'

const auth = useAuth()
const canApply = computed(() => auth.has('admin.models') && auth.has('admin.config.write'))
const canManageKeys = computed(() => auth.has('admin.models') && auth.user.value?.role === 'admin')
const nvidiaBase = 'https://integrate.api.nvidia.com/v1'
const suggestions = [
  { model: 'nvidia/nemotron-3.5-super-vl-120b-a12b', label: 'Nemotron 3.5 Super VL' },
  { model: 'nvidia/nemotron-3-ultra-550b-a55b', label: 'Nemotron 3 Ultra' },
  { model: 'nvidia/nemotron-3.5-lightning-30b-a3b', label: 'Nemotron 3.5 Lightning' }
]
const catalog = ref(null)
const extraModels = computed(() => suggestions.filter(s => !catalog.value?.presets.some(p => p.model === s.model)))
const selection = ref('')
const myKeys = ref([])
const err = ref('')
const msg = ref('')
const busy = ref('')
const loading = ref(true)

// 危险动作二次确认：点一次点亮按钮，3 秒内再点才真删，超时自动复位。
// 与 Chat.vue 历史会话删除（histArmed）同一套交互，避免两处「删除」行为不一致。
const armedKey = ref('')
let armTimer = null
function disarm() {
  armedKey.value = ''
  if (armTimer) { clearTimeout(armTimer); armTimer = null }
}
onUnmounted(disarm)

// 表单状态
const form = ref({
  model: '',
  apiKey: '',
  baseUrl: '',
  apiStyle: 'openai',
  contextWindow: 128000,
  maxTokens: 4096
})

const selectedPreset = computed(() => {
  if (!catalog.value) return null
  return catalog.value.presets.find(p => p.model === form.value.model) || null
})

const contextCap = computed(() => {
  const p = selectedPreset.value
  if (p) return p.context_window_max
  return catalog.value?.custom_context_cap || 128000
})

const contextError = computed(() => {
  const cw = Number(form.value.contextWindow)
  if (!Number.isInteger(cw) || cw <= 0) return '必须是正整数'
  if (cw > contextCap.value) return `超过该模型上限 ${contextCap.value.toLocaleString()}`
  return ''
})

const isCustom = computed(() => !selectedPreset.value)
const normalizeBase = url => (url || '').trim().replace(/\/+$/, '')
// llm.provider 是驱动名，个人密钥按供应商存放。三种操作从同一份目标取值。
const target = computed(() => {
  const p = selectedPreset.value
  const base = normalizeBase(p ? p.base_url : form.value.baseUrl)
  const style = p ? p.api_style : form.value.apiStyle
  const provider = p?.provider || (base === nvidiaBase && style === 'openai' ? 'nvidia' : 'openai')
  return { provider, model: form.value.model.trim(), base_url: base, api_style: style }
})
watch(target, () => {
  // 更换模型、协议或地址后，避免把上一项的个人密钥发送给新服务。
  form.value.apiKey = ''
  msg.value = ''
  err.value = ''
}, { flush: 'sync' })
const serverKeyMismatch = computed(() => !!catalog.value?.current.server_key_set && (
  !target.value.base_url || target.value.base_url !== normalizeBase(catalog.value.server_key_base_url) ||
  target.value.api_style !== catalog.value.current.api_style
))
const useServerKey = computed(() => !!catalog.value?.current.server_key_set &&
  !serverKeyMismatch.value && !form.value.apiKey.trim())
const modelError = computed(() => {
  if (!target.value.model || target.value.model === '__custom__') return '请填写模型 ID'
  if (!isCustom.value && selection.value === '__custom__') return '此模型已在预设中，请从列表选择。'
  if (!isCustom.value && !target.value.base_url) return '该预设缺少服务地址，请刷新模型目录。'
  try {
    const url = new URL(target.value.base_url)
    if (!target.value.base_url.startsWith('https://') || url.username || url.password || url.search || url.hash) {
      return '请使用不含凭据、查询或片段的 HTTPS 地址'
    }
  } catch { return '请填写有效的 HTTPS 地址' }
  return ''
})
const outputError = computed(() => !Number.isInteger(form.value.maxTokens) || form.value.maxTokens <= 0)
const canTest = computed(() => auth.has('admin.models') && !modelError.value && !contextError.value &&
  (!!form.value.apiKey.trim() || useServerKey.value))
const configuredKey = computed(() => {
  const { model, base_url, api_style, provider } = target.value
  const matches = myKeys.value.filter(k => k.model === model && normalizeBase(k.base_url) === base_url && k.api_style === api_style)
  return matches.find(k => k.provider === provider) ||
    (provider === 'nvidia' && matches.find(k => k.provider === 'openai'))
})
const keyConfigured = computed(() => !!configuredKey.value)

const keyId = (k) => `${k.provider}/${k.model}`

onMounted(load)

async function load() {
  err.value = ''
  loading.value = true
  try {
    catalog.value = await api.models()
    const cur = catalog.value.current
    form.value.model = cur.model
    selection.value = selectedPreset.value || extraModels.value.some(s => s.model === cur.model) ? cur.model : '__custom__'
    form.value.baseUrl = selectedPreset.value?.base_url || cur.base_url || ''
    form.value.apiStyle = selectedPreset.value?.api_style || cur.api_style
    form.value.contextWindow = cur.context_window
    form.value.maxTokens = cur.max_tokens
    if (canManageKeys.value && catalog.value.secret_store_available) {
      const r = await api.myKeys()
      myKeys.value = r.keys || []
    }
  } catch (e) {
    err.value = e.message
  } finally {
    loading.value = false
  }
}

function onPresetChange() {
  form.value.apiKey = ''
  msg.value = ''
  err.value = ''
  form.value.model = selection.value === '__custom__' ? '' : selection.value
  const p = selectedPreset.value
  form.value.apiStyle = p?.api_style || 'openai'
  form.value.baseUrl = p ? p.base_url : (form.value.model ? nvidiaBase : '')
  form.value.contextWindow = Math.min(form.value.contextWindow, contextCap.value)
}

async function saveKey() {
  if (!canManageKeys.value || !catalog.value?.secret_store_available || busy.value || modelError.value) return
  err.value = ''
  msg.value = ''
  if (!form.value.apiKey.trim()) {
    err.value = '请填写 API Key'
    return
  }
  busy.value = 'key'
  try {
    await api.putMyKey({
      ...target.value,
      provider: configuredKey.value?.provider || target.value.provider,
      api_key: form.value.apiKey.trim()
    })
    form.value.apiKey = ''
    msg.value = '密钥已加密保存（本页不再显示，后端也不会回显）'
    const r = await api.myKeys()
    myKeys.value = r.keys || []
  } catch (e) {
    err.value = e.message
  } finally {
    busy.value = ''
  }
}

async function removeKey(k) {
  if (!canManageKeys.value || !catalog.value?.secret_store_available || busy.value) return
  const id = keyId(k)
  // 第一下只点亮，第二下才执行；误触一次不会丢密钥
  if (armedKey.value !== id) {
    armedKey.value = id
    if (armTimer) clearTimeout(armTimer)
    armTimer = setTimeout(disarm, 3000)
    return
  }
  disarm()
  err.value = ''
  msg.value = ''
  busy.value = 'del-' + k.model
  try {
    await api.deleteMyKey(k.provider, k.model)
    msg.value = `已删除 ${k.provider} / ${k.model}`
    const r = await api.myKeys()
    myKeys.value = r.keys || []
  } catch (e) {
    err.value = e.message
  } finally {
    busy.value = ''
  }
}

async function testConnection() {
  if (!canTest.value || busy.value) return
  err.value = ''
  msg.value = ''
  if (contextError.value) {
    err.value = '上下文窗口不合法：' + contextError.value
    return
  }
  busy.value = 'test'
  try {
    const r = await api.testModel({
      ...target.value,
      api_key: form.value.apiKey.trim(),
      use_server_key: useServerKey.value
    })
    msg.value = `连接成功：${r.model}（${r.api_style}，${r.latency_ms} ms）→ ${r.reply_preview || '（空回复）'}`
  } catch (e) {
    err.value = e.message
  } finally {
    busy.value = ''
  }
}

async function applyModel() {
  if (!canApply.value || busy.value || modelError.value || outputError.value || serverKeyMismatch.value) return
  err.value = ''
  msg.value = ''
  if (contextError.value) {
    err.value = '上下文窗口不合法：' + contextError.value
    return
  }
  busy.value = 'apply'
  try {
    const current = catalog.value.current
    const patch = {
      'llm.provider': current.provider === 'fake' && current.model === target.value.model ? 'fake' : 'openai',
      'llm.api_style': target.value.api_style,
      'llm.model': target.value.model,
      'llm.base_url': target.value.base_url,
      'llm.context_window': Number(form.value.contextWindow),
      'llm.max_tokens': Number(form.value.maxTokens)
    }
    const res = await api.putConfig(patch, false)
    if (res.rejected?.length) {
      err.value = '部分模型参数未应用，请重新加载并核对当前配置。'
      return
    }
    current.model = patch['llm.model']
    current.provider = patch['llm.provider']
    current.api_style = patch['llm.api_style']
    current.base_url = patch['llm.base_url']
    msg.value = `已应用 ${Object.keys(res.applied || {}).length} 项（仅当前进程生效；密钥不入 config.yaml）`
  } catch (e) {
    err.value = e.message
  } finally {
    busy.value = ''
  }
}
</script>

<template>
  <!-- 首屏三态：加载 / 错误 / 有数据。错误时必须带原因，不能只留白 -->
  <div v-if="loading && !catalog" class="card">
    <div class="card-head">模型与 API</div>
    <div class="card-body">
      <span class="skeleton" style="display: block; width: 42%"></span>
      <span class="skeleton" style="display: block; width: 68%; margin-top: var(--sp-2)"></span>
    </div>
    <div class="empty sm">正在读取模型目录与当前配置…</div>
  </div>

  <div v-else-if="err && !catalog" class="card">
    <div class="state-err" role="alert">
      <span class="strong">模型目录加载失败</span>
      <span class="small">{{ err }}</span>
    </div>
    <div class="empty">
      无法读取 /api/models。确认服务已启动，且当前账号为管理员；文件权限或未登录都会导致此错误。
      <div style="margin-top: var(--sp-2)">
        <button class="btn sm" @click="load">重试</button>
      </div>
    </div>
  </div>

  <template v-else-if="catalog">
    <div v-if="err" class="state-err" role="alert">
      <span class="strong">操作未完成</span>
      <span class="small">{{ err }}</span>
    </div>
    <div v-if="msg" class="banner info" role="status">{{ msg }}</div>

    <!-- ① 对话模型 -->
    <div class="card tight">
      <div class="card-head">
        对话模型
        <span class="hint">当前使用 {{ catalog.current.model }}</span>
      </div>
      <div class="card-body">
        <div class="row wrap model-actions">
          <button class="btn" :disabled="!!busy || !canTest" @click="testConnection">
            {{ busy === 'test' ? '测试中…' : '测试连接' }}
          </button>
          <button v-if="canApply" class="btn primary" :disabled="!!busy || !!contextError || !!modelError || outputError || serverKeyMismatch" @click="applyModel">
            {{ busy === 'apply' ? '应用中…' : '应用为当前模型' }}
          </button>
          <span v-if="canApply" class="small dim">仅当前进程生效</span>
        </div>
        <div class="field-hint">测试连接会向所选服务发起一次请求。{{ !canTest && !serverKeyMismatch && !modelError && !contextError ? '缺少可用于测试的密钥。' : '' }}</div>
        <div v-if="serverKeyMismatch" class="banner" role="status">
          服务地址或协议与现有服务密钥不匹配，已停用密钥复用{{ canApply ? '并暂停应用' : '' }}。请切回原服务，或由管理员更新服务配置。
        </div>
        <div class="divider"></div>
        <div class="grid grid-2">
          <div>
            <label class="field" for="ms-model">模型</label>
            <select id="ms-model" v-model="selection" class="select" :disabled="!!busy" @change="onPresetChange">
              <option v-for="p in catalog.presets" :key="p.model" :value="p.model">
                {{ p.label }}{{ p.free_tier_ok === false ? '（免费层不可用）' : '' }}
              </option>
              <optgroup v-if="extraModels.length" label="NVIDIA 试用建议">
                <option v-for="s in extraModels" :key="s.model" :value="s.model">{{ s.label }}</option>
              </optgroup>
              <option value="__custom__">自定义（OpenAI 兼容）…</option>
            </select>
            <div v-if="selection !== '__custom__'" class="field-hint mono">{{ form.model }}</div>
            <div v-if="!isCustom && !modelError" class="field-hint mono">{{ target.base_url }}</div>
            <div v-if="selectedPreset?.note" class="field-hint">{{ selectedPreset.note }}</div>
          </div>

          <div>
            <label class="field" for="ms-style">协议</label>
            <select id="ms-style" v-model="form.apiStyle" class="select" :disabled="!!busy || !isCustom">
              <option value="openai">OpenAI 兼容</option>
              <option value="gemini">Gemini（Interactions API）</option>
            </select>
            <div class="field-hint">{{ isCustom ? '请使用目标服务支持的协议。' : '预设模型的协议由模型目录指定。' }}</div>
          </div>
        </div>

        <div v-if="selectedPreset?.free_tier_ok === false" class="banner">
          该模型在免费层实测配额为 0（429），需升级付费层后再用。
        </div>

        <div v-if="selection === '__custom__'" style="margin-top: var(--sp-3)">
          <label class="field" for="ms-id">模型 ID</label>
          <input id="ms-id" v-model.trim="form.model" :disabled="!!busy" class="input" autocomplete="off" />
        </div>
        <div v-if="isCustom" style="margin-top: var(--sp-3)">
          <label class="field" for="ms-base">Base URL</label>
          <input id="ms-base" v-model.trim="form.baseUrl" :disabled="!!busy" class="input" placeholder="https://your-endpoint/v1" />
          <div class="banner bad">
            必须 https://。API Key 会明文发送到该地址，请只填你信任的端点。
          </div>
        </div>
        <div v-if="modelError" class="warn-text small" role="alert">{{ modelError }}</div>

        <div class="divider"></div>

        <div class="grid grid-2">
          <div>
            <label class="field" for="ms-ctx">上下文窗口（tokens）</label>
            <input id="ms-ctx" v-model.number="form.contextWindow" type="number" class="input" :max="contextCap" />
            <div class="field-hint">
              该模型上限 {{ contextCap.toLocaleString() }}。调大意味着单次可塞更多证据条文，
              但更贵也更慢；超过上限会被静默截断或直接报错。
            </div>
            <div v-if="contextError" class="warn-text small" style="margin-top: var(--sp-1)">{{ contextError }}</div>
          </div>

          <div>
            <label class="field" for="ms-max">输出上限（tokens）</label>
            <input id="ms-max" v-model.number="form.maxTokens" type="number" min="1" class="input" />
            <div v-if="outputError" class="warn-text small" role="alert">输出上限必须是正整数</div>
            <div class="field-hint">
              答案正文与引用标记共用这份预算。调小会让长条文答案被截断，调大则抬高单次成本。
            </div>
          </div>
        </div>

      </div>
    </div>

    <!-- ② 我的 API Key：约束性文案升格为 banner.info，占据卡内第一屏 -->
    <div v-if="canManageKeys" class="card tight">
      <div class="card-head">
        我的 API Key
        <span class="hint">每个用户互不可见</span>
      </div>
      <div class="card-body">
        <div class="banner info">
          <b>密钥只写不读。</b>保存后本页只显示「已配置」，既不再回显明文，也不提供查看入口；
          服务端以 CIVIL_QA_SECRET_KEY 加密存储，接口只返回密钥元信息。
          一旦忘记只能覆盖重填。
        </div>

        <div v-if="!catalog.secret_store_available" class="banner bad">
          密钥存储未启用（服务端未配置 CIVIL_QA_SECRET_KEY）。此功能整体关闭，
          <b>不会</b>降级为明文存储。请让管理员配置该环境变量后重启。
        </div>

        <template v-else>
          <div style="margin-top: var(--sp-3)">
            <label class="field" for="ms-key">API Key</label>
            <input
              id="ms-key"
              v-model="form.apiKey"
              type="password"
              class="input"
              autocomplete="off"
              placeholder="粘贴后加密保存，之后不会再显示"
            />
            <div class="field-hint">
              当前模型 <span class="mono">{{ form.model }}</span>
              <span v-if="keyConfigured" class="ok-text"> · 已配置密钥</span>
              <span v-else class="dim"> · 未配置个人密钥</span>
            </div>
          </div>

          <div class="row wrap" style="margin-top: var(--sp-3)">
            <button class="btn" :disabled="!!busy || !form.apiKey.trim() || !!modelError" @click="saveKey">
              {{ busy === 'key' ? '保存中…' : '加密保存' }}
            </button>
            <span class="spacer"></span>
            <span class="small dim">同 provider + model 覆盖</span>
          </div>

          <div class="divider"></div>

          <div v-if="!myKeys.length" class="empty sm">
            还没有配置任何个人密钥。未配置时按服务级密钥调用；如需用自己的额度，在上方填入后保存。
          </div>
          <template v-else>
            <div class="table-scroll">
              <table class="table">
                <caption>已配置的密钥（仅元信息，不含明文）</caption>
                <thead>
                  <tr>
                    <th>供应商</th>
                    <th>模型</th>
                    <th>协议</th>
                    <th>更新时间</th>
                    <th class="num">操作</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="k in myKeys" :key="keyId(k)">
                    <td class="mono">{{ k.provider }}</td>
                    <td class="mono strong">{{ k.model }}</td>
                    <td><span class="tag neutral">{{ k.api_style }}</span></td>
                    <td class="mono small dim nowrap">{{ fmtTime(k.updated_at) }}</td>
                    <td class="num">
                      <button
                        class="btn sm danger"
                        :class="{ armed: armedKey === keyId(k) }"
                        :disabled="!!busy"
                        :aria-label="`删除密钥：${k.provider} / ${k.model}${armedKey === keyId(k) ? '（再次点击确认）' : ''}`"
                        @click="removeKey(k)"
                      >
                        {{ armedKey === keyId(k) ? '确认删除' : '删除' }}
                      </button>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div class="field-hint">删除只影响你自己的这一条记录；重复点击会在 3 秒后自动复位。</div>
          </template>
        </template>
      </div>
    </div>

    <!-- ③ 向量模型：第二条约束性文案，同样是 banner 级 -->
    <div v-if="catalog.embedding_presets?.length" class="card tight">
      <div class="card-head">
        向量模型（勿随意切换）
        <span class="hint">本页不提供切换入口</span>
      </div>
      <div class="card-body">
        <div class="banner bad">
          <b>换向量模型要重建整个索引。</b>不同 embedding 模型的向量空间互不兼容
          （当前 NVIDIA 为 2048 维、Gemini 为 3072 维）。切换后必须全量重建索引，
          否则相似度会「能算但无意义」——检索仍返回结果，但排序是噪声。
        </div>

        <div class="table-scroll" style="margin-top: var(--sp-3)">
          <table class="table">
            <caption>候选向量模型（只读展示）</caption>
            <thead>
              <tr><th>模型</th><th>说明</th><th>供应商</th></tr>
            </thead>
            <tbody>
              <tr v-for="p in catalog.embedding_presets" :key="p.model">
                <td class="mono strong">{{ p.model }}</td>
                <td class="small">{{ p.label }}</td>
                <td><span class="tag neutral">{{ p.provider }}</span></td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </template>
</template>

<style scoped>
.card-head .hint { overflow-wrap: anywhere; }
@media (max-width: 720px) {
  .model-actions { gap: var(--sp-2); }
  .model-actions button { min-height: 44px; padding-inline: var(--sp-3); flex: auto; }
}
</style>
