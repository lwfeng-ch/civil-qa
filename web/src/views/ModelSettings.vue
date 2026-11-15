<script setup>
/**
 * 模型与 API 配置。
 *
 * 设计取向（与后端 api/models.py 一一对应）：
 *   1. **密钥只写不读**：页面只显示「已配置 / 未配置」，后端永不回显明文。
 *   2. **双端校验**：上下文窗口上限在页面拦一次、后端 PUT 时再拦一次——前端能被绕过。
 *   3. **候选模型来自后端预设表**：不在前端硬编码模型清单（那会与后端漂移）。
 *   4. **区分「对话模型」与「向量模型」**：换向量模型会要求重建索引，不能混在下拉里。
 */
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'

const catalog = ref(null)
const myKeys = ref([])
const err = ref('')
const msg = ref('')
const busy = ref('')

// 表单状态
const form = ref({
  provider: 'nvidia',
  model: 'nvidia/nemotron-3.5-bolt-e4b',
  apiKey: '',
  baseUrl: '',
  apiStyle: 'openai',
  contextWindow: 128000,
  maxTokens: 4096,
  useServerKey: true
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
  if (!Number.isFinite(cw) || cw <= 0) return '必须是正整数'
  if (cw > contextCap.value) return `超过该模型上限 ${contextCap.value.toLocaleString()}`
  return ''
})

const isCustom = computed(() => !selectedPreset.value)
const keyConfigured = computed(() => {
  const m = form.value.model
  return myKeys.value.some(k => k.model === m)
})

onMounted(load)

async function load() {
  err.value = ''
  try {
    catalog.value = await api.models()
    const cur = catalog.value.current
    form.value.provider = cur.provider
    form.value.model = cur.model
    form.value.apiStyle = cur.api_style
    form.value.contextWindow = cur.context_window
    form.value.maxTokens = cur.max_tokens
    form.value.useServerKey = cur.server_key_set
    if (catalog.value.secret_store_available) {
      const r = await api.myKeys()
      myKeys.value = r.keys || []
    }
  } catch (e) {
    err.value = e.message
  }
}

function onPresetChange() {
  const p = selectedPreset.value
  if (!p) return
  form.value.provider = p.provider
  form.value.apiStyle = p.api_style
  form.value.baseUrl = ''
  form.value.contextWindow = Math.min(form.value.contextWindow, p.context_window_max)
}

async function saveKey() {
  err.value = ''
  msg.value = ''
  if (!form.value.apiKey.trim()) {
    err.value = '请填写 API Key'
    return
  }
  busy.value = 'key'
  try {
    await api.putMyKey({
      provider: form.value.provider,
      model: form.value.model,
      api_key: form.value.apiKey.trim(),
      base_url: form.value.baseUrl.trim(),
      api_style: form.value.apiStyle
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
  err.value = ''
  msg.value = ''
  if (contextError.value) {
    err.value = '上下文窗口不合法：' + contextError.value
    return
  }
  busy.value = 'test'
  try {
    const r = await api.testModel({
      provider: form.value.provider,
      model: form.value.model,
      api_style: form.value.apiStyle,
      base_url: form.value.baseUrl.trim(),
      api_key: form.value.apiKey.trim(),
      use_server_key: form.value.useServerKey && !form.value.apiKey.trim()
    })
    msg.value = `连接成功：${r.model}（${r.api_style}，${r.latency_ms} ms）→ ${r.reply_preview || '（空回复）'}`
  } catch (e) {
    err.value = e.message
  } finally {
    busy.value = ''
  }
}

async function applyModel() {
  err.value = ''
  msg.value = ''
  if (contextError.value) {
    err.value = '上下文窗口不合法：' + contextError.value
    return
  }
  busy.value = 'apply'
  try {
    const patch = {
      'llm.provider': form.value.provider === 'fake' ? 'fake' : 'openai',
      'llm.api_style': form.value.apiStyle,
      'llm.model': form.value.model,
      'llm.context_window': Number(form.value.contextWindow),
      'llm.max_tokens': Number(form.value.maxTokens)
    }
    // base_url 只在自定义时下发，避免把预设地址写进 config.yaml 后与预设表脱钩
    if (isCustom.value && form.value.baseUrl.trim()) {
      patch['llm.base_url'] = form.value.baseUrl.trim()
    }
    const res = await api.putConfig(patch, false)
    msg.value = `已应用 ${Object.keys(res.applied || {}).length} 项（仅当前进程生效；密钥不入 config.yaml）`
  } catch (e) {
    err.value = e.message
  } finally {
    busy.value = ''
  }
}
</script>

<template>
  <div v-if="err && !catalog" class="card"><div class="empty">{{ err }}</div></div>
  <template v-else-if="catalog">
    <div v-if="err" class="card tight"><div class="card-body err-text">{{ err }}</div></div>
    <div v-if="msg" class="card tight"><div class="card-body ok-text">{{ msg }}</div></div>

    <div class="card tight">
      <div class="card-head">
        对话模型
        <span class="hint">选择内置供应商，或填自己的 OpenAI 兼容端点</span>
      </div>
      <div class="card-body">
        <label class="row">
          <span class="lbl">模型</span>
          <select v-model="form.model" class="input" @change="onPresetChange">
            <option v-for="p in catalog.presets" :key="p.model" :value="p.model">
              {{ p.label }}{{ p.free_tier_ok === false ? '（免费层不可用）' : '' }}
            </option>
            <option value="__custom__">自定义（OpenAI 兼容）…</option>
          </select>
        </label>

        <p v-if="selectedPreset?.note" class="note">{{ selectedPreset.note }}</p>
        <p v-if="selectedPreset?.free_tier_ok === false" class="warn-text">
          该模型在免费层实测配额为 0（429），需升级付费层后再用。
        </p>

        <label v-if="isCustom" class="row">
          <span class="lbl">Base URL</span>
          <input v-model="form.baseUrl" class="input" placeholder="https://your-endpoint/v1" />
        </label>
        <p v-if="isCustom" class="note">
          必须 https://。API Key 会明文发送到该地址，请只填你信任的端点。
        </p>

        <label class="row">
          <span class="lbl">协议</span>
          <select v-model="form.apiStyle" class="input">
            <option value="openai">OpenAI 兼容</option>
            <option value="gemini">Gemini（Interactions API）</option>
          </select>
        </label>

        <label class="row">
          <span class="lbl">上下文窗口</span>
          <input v-model.number="form.contextWindow" type="number" class="input" :max="contextCap" />
        </label>
        <p class="note">该模型上限 {{ contextCap.toLocaleString() }}；超出会被截断或直接报错。</p>
        <p v-if="contextError" class="warn-text">{{ contextError }}</p>

        <label class="row">
          <span class="lbl">输出上限</span>
          <input v-model.number="form.maxTokens" type="number" class="input" />
        </label>

        <div class="actions">
          <button class="btn" :disabled="!!busy" @click="testConnection">
            {{ busy === 'test' ? '测试中…' : '测试连接' }}
          </button>
          <button class="btn primary" :disabled="!!busy || !!contextError" @click="applyModel">
            {{ busy === 'apply' ? '应用中…' : '应用为当前模型' }}
          </button>
        </div>
        <p class="note">
          应用只改当前进程的配置，**不会**写入 config.yaml；密钥永远不会写入配置文件。
        </p>
      </div>
    </div>

    <div class="card tight">
      <div class="card-head">
        我的 API Key
        <span class="hint">加密存储、只写不读；每个用户互不可见</span>
      </div>
      <div class="card-body">
        <p v-if="!catalog.secret_store_available" class="warn-text">
          密钥存储未启用（服务端未配置 CIVIL_QA_SECRET_KEY）。此功能整体关闭，
          <b>不会</b>降级为明文存储。请让管理员配置该环境变量后重启。
        </p>
        <template v-else>
          <label class="row">
            <span class="lbl">API Key</span>
            <input
              v-model="form.apiKey"
              type="password"
              class="input"
              autocomplete="off"
              placeholder="粘贴后保存，之后不会再显示"
            />
          </label>
          <div class="actions">
            <button class="btn" :disabled="!!busy || !form.apiKey" @click="saveKey">
              {{ busy === 'key' ? '保存中…' : '加密保存' }}
            </button>
            <span v-if="keyConfigured" class="note ok-text">该模型已配置密钥</span>
          </div>

          <div v-if="myKeys.length" class="keylist">
            <div v-for="k in myKeys" :key="k.provider + k.model" class="keyrow">
              <span class="mono">{{ k.provider }}</span>
              <span class="mono">{{ k.model }}</span>
              <span class="hint">{{ k.api_style }}</span>
              <button class="btn tiny danger" :disabled="!!busy" @click="removeKey(k)">删除</button>
            </div>
          </div>
          <p v-else class="note">还没有配置任何个人密钥。</p>
        </template>
      </div>
    </div>

    <div v-if="catalog.embedding_presets?.length" class="card tight">
      <div class="card-head">
        向量模型（勿随意切换）
        <span class="hint">换它会要求重建整个索引</span>
      </div>
      <div class="card-body">
        <div v-for="p in catalog.embedding_presets" :key="p.model" class="keyrow">
          <span class="mono">{{ p.model }}</span>
          <span class="hint">{{ p.label }}</span>
        </div>
        <p class="warn-text">
          不同 embedding 模型的向量空间互不兼容（当前 NVIDIA 为 2048 维、Gemini 为 3072 维）。
          切换后必须全量重建索引，否则相似度会「能算但无意义」。本页不提供切换入口。
        </p>
      </div>
    </div>
  </template>
</template>

<style scoped>
.row { display: flex; align-items: center; gap: 12px; margin: 10px 0; }
.lbl { width: 92px; flex: none; color: var(--muted, #888); font-size: 13px; }
.input { flex: 1; min-width: 0; }
.note { color: var(--muted, #888); font-size: 12px; margin: 4px 0 12px; }
.ok-text { color: #2e7d32; }
.warn-text { color: #b26a00; font-size: 12px; margin: 6px 0; }
.err-text { color: #c62828; }
.actions { display: flex; align-items: center; gap: 10px; margin: 14px 0 6px; }
.keylist { margin-top: 12px; border-top: 1px solid var(--line, #eee); }
.keyrow {
  display: flex; align-items: center; gap: 12px;
  padding: 8px 0; border-bottom: 1px solid var(--line, #f2f2f2); font-size: 13px;
}
.mono { font-family: ui-monospace, Menlo, Consolas, monospace; }
.btn.tiny { padding: 2px 8px; font-size: 12px; }
.btn.danger { color: #c62828; }
</style>
