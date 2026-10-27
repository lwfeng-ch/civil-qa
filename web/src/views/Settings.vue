<script setup>
import { onMounted, ref } from 'vue'
import { api } from '../api'

const cfg = ref(null)
const persist = ref(false)
const saving = ref(false)
const msg = ref('')
const err = ref('')

const loopFields = [
  { key: 'max_turns', label: '轮数上限', step: 1 },
  { key: 'wall_time_s', label: '墙钟上限 (s)', step: 10 },
  { key: 'token_budget', label: 'token 预算', step: 1000 },
  { key: 'action_budget', label: '动作预算 (次)', step: 1 },
  { key: 'doom_repeats', label: '等价动作阈值', step: 1, hint: '触发值 = 本值 + 1' },
  { key: 'no_progress_rounds', label: '零新增轮数', step: 1 },
  { key: 'max_plan_queries', label: '单次计划查询数', step: 1 },
  { key: 'observation_max_chars', label: '观察截尾字数', step: 100 },
  { key: 'verify_max_retries', label: '验收重试次数', step: 1 }
]

const verifyFields = [
  { key: 'max_citations', label: '引用上限', step: 1 },
  { key: 'number_anchor', label: 'L1 数值锚定', bool: true },
  { key: 'article_anchor', label: 'L2 条文号锚定', bool: true },
  { key: 'repeal_guard', label: '时效守卫', bool: true }
]

onMounted(async () => {
  try { cfg.value = await api.config() } catch (e) { err.value = e.message }
})

async function save() {
  saving.value = true
  msg.value = ''
  err.value = ''
  const patch = {}
  for (const [k, v] of Object.entries(cfg.value.loop)) patch[`loop.${k}`] = v
  for (const [k, v] of Object.entries(cfg.value.retrieval)) patch[`retrieval.${k}`] = v
  for (const [k, v] of Object.entries(cfg.value.verify)) patch[`verify.${k}`] = v
  try {
    const res = await api.putConfig(patch, persist.value)
    msg.value = persist.value
      ? `已应用并写入 config.yaml（${Object.keys(res.applied).length} 项）`
      : `已应用 ${Object.keys(res.applied).length} 项，仅当前进程生效`
  } catch (e) {
    err.value = e.message
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div v-if="err && !cfg" class="card"><div class="empty">{{ err }}</div></div>
  <template v-else-if="cfg">
    <div class="card tight">
      <div class="card-head">循环门控 <span class="hint">每轮开头评估，首个触发者定生死</span></div>
      <div class="card-body">
        <div class="grid grid-3">
          <div v-for="f in loopFields" :key="f.key">
            <label class="field">{{ f.label }}</label>
            <input v-model.number="cfg.loop[f.key]" type="number" :step="f.step" class="input" />
            <div v-if="f.hint" class="small dim" style="margin-top: 3px">{{ f.hint }}</div>
          </div>
        </div>
      </div>
    </div>

    <div class="card tight" style="margin-top: 14px">
      <div class="card-head">检索策略 <span class="hint">改动会重建检索器</span></div>
      <div class="card-body">
        <div class="grid grid-3">
          <div>
            <label class="field">返回条数 top_k</label>
            <input v-model.number="cfg.retrieval.top_k" type="number" min="3" max="30" class="input" />
          </div>
          <div>
            <label class="field">RRF k</label>
            <input v-model.number="cfg.retrieval.rrf_k" type="number" class="input" />
          </div>
          <div>
            <label class="field">条号加成</label>
            <input v-model.number="cfg.retrieval.article_boost" type="number" step="0.5" class="input" />
          </div>
        </div>
        <div class="divider"></div>
        <div class="row wrap" style="gap: 20px">
          <label class="row" style="gap: 8px; cursor: pointer">
            <input type="checkbox" v-model="cfg.retrieval.domain_prior" />
            <span class="small">编章软先验</span>
          </label>
          <label class="row" style="gap: 8px; cursor: pointer">
            <input type="checkbox" v-model="cfg.retrieval.vector_enabled" />
            <span class="small">向量检索（NVIDIA embed）</span>
          </label>
          <label class="row" style="gap: 8px; cursor: pointer">
            <input type="checkbox" v-model="cfg.retrieval.rerank_enabled" />
            <span class="small">NVIDIA 精排</span>
          </label>
        </div>
        <div class="small dim" style="margin-top: 10px">
          向量与精排默认走 NVIDIA NIM，需在 .env 配置 NVIDIA_API_KEY 并先执行一次 ingest 建向量索引；无网络时可关闭退回 BM25-only。
        </div>
      </div>
    </div>

    <div class="card tight" style="margin-top: 14px">
      <div class="card-head">验收开关 <span class="hint">关闭即失去对应拦截能力，实验对照时使用</span></div>
      <div class="card-body">
        <div class="grid grid-3">
          <div v-for="f in verifyFields" :key="f.key">
            <label class="field">{{ f.label }}</label>
            <label v-if="f.bool" class="row" style="gap: 8px; cursor: pointer; padding-top: 6px">
              <input type="checkbox" v-model="cfg.verify[f.key]" />
              <span class="small">{{ cfg.verify[f.key] ? '启用' : '关闭' }}</span>
            </label>
            <input v-else v-model.number="cfg.verify[f.key]" type="number" class="input" />
          </div>
        </div>
      </div>
    </div>

    <div class="card" style="margin-top: 14px">
      <div class="row wrap">
        <label class="row" style="gap: 8px; cursor: pointer">
          <input type="checkbox" v-model="persist" />
          <span class="small">写入 config.yaml（会丢失文件内注释）</span>
        </label>
        <div class="spacer"></div>
        <span v-if="msg" class="small" style="color: var(--ok)">{{ msg }}</span>
        <span v-if="err" class="small" style="color: var(--bad)">{{ err }}</span>
        <button class="btn primary" :disabled="saving" @click="save">{{ saving ? '保存中…' : '应用配置' }}</button>
      </div>
    </div>
  </template>
</template>
