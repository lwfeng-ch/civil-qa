<script setup>
/**
 * 参数配置。
 *
 * 分组切换保留草稿，保存时只提交本页明确展示且已经修改的字段。
 *
 * 改造点（信息层级）：
 *   - 每个字段都补一行 `.field-hint`，说清「值变大 / 变小意味着什么」。
 *     尤其是预算类与门控阈值：改造前只有一个 input 和数字，调参全靠猜，
 *     而这几项直接决定「更早停机」还是「更多轮次」——写反了会互相抵消。
 *   - 字段不再用 `.grid-3`（≤720px 会挤成一列长表单），改用 `.grid-2`：
 *     两列在中等宽度仍然可读，窄屏才落成一列。
 *   - 错误与成功状态用 `.state-err` / `.banner.info`，不用内联色。
 */
import { onMounted, ref, computed, watch } from 'vue'
import { api } from '../api'
import { useAuth } from '../useAuth'

const auth = useAuth()
const canWrite = computed(() => auth.has('admin.config.write'))
const section = ref('loop')
const saved = ref({})
const cfg = ref(null)
const persist = ref(false)
const saving = ref(false)
const msg = ref('')
const err = ref('')
const loading = ref(true)

const loopFields = [
  {
    key: 'max_turns', label: '轮数上限', step: 1,
    hint: '一轮 = 一次模型决策。调大给模型更多翻证据的机会，但每轮都花一次生成成本；调小会提前收卷，复杂多问点容易答不全。'
  },
  {
    key: 'wall_time_s', label: '墙钟上限 (s)', step: 10,
    hint: '单次作答的总时长闸门。调小先命中的是它，长问题会以「门控降级」收尾；调大则让检索+多轮有更多时间。'
  },
  {
    key: 'token_budget', label: 'token 预算', step: 1000,
    hint: '整次作答累计消耗的上限（含每次决策与生成）。调大意味着能读更多证据、写更长答案；调小会先触发预算提醒与收卷。'
  },
  {
    key: 'action_budget', label: '动作预算 (次)', step: 1,
    hint: '允许调用检索类工具的次数上限。调大鼓励多轮补充检索，调小更快交卷但召回覆盖变窄。'
  },
  {
    key: 'doom_repeats', label: '等价动作阈值', step: 1,
    hint: '连续重复同一个等价动作达到该次数即判 DOOM 并停机。触发值 = 本值 + 1；调大容忍更多无效重试，调小更快止损。'
  },
  {
    key: 'no_progress_rounds', label: '零新增轮数', step: 1,
    hint: '连续多少轮证据池没有新增条文就收卷。调大容许模型在饱和证据上再想一会儿，调小则早停省成本。'
  },
  {
    key: 'max_plan_queries', label: '单次计划查询数', step: 1,
    hint: '一次 submit_plan 里最多允许输出的查询条数。调大能并行覆盖更多表述，但每次检索的耗时与噪声也随之上升。'
  },
  {
    key: 'observation_max_chars', label: '观察截尾字数', step: 100,
    hint: '回灌给模型的检索观察文本长度上限。调小省 token 但可能截掉关键条文后半句；调大更完整、更耗预算。'
  },
  {
    key: 'verify_max_retries', label: '验收重试次数', step: 1,
    hint: '验收不通过后允许模型重写的次数。调大提高最终通过率但拉长延迟；调成 0 表示一次不过即降级。'
  }
]

const verifyFields = [
  {
    key: 'max_citations', label: '引用上限', step: 1,
    hint: '单次答案允许引用的条文条数上限。调大能覆盖更多争点，但也抬高「多引一条错的」的风险——精确率通常随引用数下降。'
  },
  {
    key: 'number_anchor', label: 'L1 数值锚定', bool: true,
    hint: '校验答案里的数值（期限、比例、金额）是否与所引条文一致。关闭后 L1 拦截能力消失，实验对照时才关。'
  },
  {
    key: 'article_anchor', label: 'L2 条文号锚定', bool: true,
    hint: '校验引用的条号真实存在于现行文本中——这是拦「编造条文号」的主闸门。关闭等于不校验条号是否存在。'
  },
  {
    key: 'repeal_guard', label: '时效守卫', bool: true,
    hint: '拦截对《合同法》等已废止法律的引用。关闭后模型可以拿废止法当现行依据，属于能力回退。'
  }
]

const retrievalHints = {
  top_k: '每次检索返回的候选条数。调大召回更全但精排与上下文字段更贵；调小更快更省，但跨章问题容易漏。',
  rrf_k: 'RRF 融合的平滑常数，越小越偏向排名靠前的那一路（词法 / 向量）。默认 60，一般不需要动。',
  article_boost: '查询里点名条号时给该条的加成倍数。调大确保点名条优先，但过大会压掉别的相关条文。'
}

const groups = [
  { key: 'loop', label: '循环门控', fields: loopFields },
  { key: 'retrieval', label: '检索策略', fields: [
    { key: 'top_k', label: '返回条数' }, { key: 'rrf_k', label: 'RRF k' },
    { key: 'article_boost', label: '条号加成' }, { key: 'domain_prior', label: '编章软先验', bool: true },
    { key: 'vector_enabled', label: '向量检索', bool: true }, { key: 'rerank_enabled', label: '精排', bool: true }
  ] },
  { key: 'verify', label: '验收开关', fields: verifyFields }
]

const changes = computed(() => cfg.value ? groups.flatMap(group =>
  group.fields.filter(f => cfg.value[group.key][f.key] !== saved.value[group.key][f.key])
    .map(f => ({ ...f, group: group.key, value: cfg.value[group.key][f.key] }))
) : [])
const invalid = computed(() => changes.value.find(f => {
  if (f.bool) return typeof f.value !== 'boolean'
  if (!Number.isFinite(f.value) || f.value < 0) return true
  if (f.key === 'wall_time_s' || f.key === 'article_boost') return f.value === 0
  if (!Number.isInteger(f.value)) return true
  if (f.key === 'top_k') return f.value < 3 || f.value > 30
  return ['rrf_k', 'max_turns', 'max_plan_queries'].includes(f.key) && f.value === 0
}))

function resetDraft() {
  for (const f of changes.value) cfg.value[f.group][f.key] = saved.value[f.group][f.key]
  persist.value = false
}

watch([changes, persist], () => {
  if (saving.value) return
  msg.value = ''
  err.value = ''
}, { flush: 'sync' })

async function reload() {
  err.value = ''
  loading.value = true
  try {
    const data = await api.config()
    saved.value = Object.fromEntries(groups.map(({ key }) => [key, { ...data[key] }]))
    cfg.value = data
  } catch (e) {
    err.value = e.message
  } finally {
    loading.value = false
  }
}

onMounted(reload)

const persistHint = computed(() => persist.value
  ? '将当前进程的全部配置写回文件，原有注释会丢失。'
  : '仅当前进程生效，重启后恢复。')

async function save() {
  if (!canWrite.value || saving.value || invalid.value || !changes.value.length) return
  saving.value = true
  msg.value = ''
  err.value = ''
  const patch = Object.fromEntries(changes.value.map(f => [`${f.group}.${f.key}`, f.value]))
  try {
    const res = await api.putConfig(patch, persist.value)
    const applied = res.applied || {}
    for (const f of changes.value) {
      const path = `${f.group}.${f.key}`
      if (Object.hasOwn(applied, path)) saved.value[f.group][f.key] = applied[path]
    }
    if (changes.value.length) {
      err.value = `以下参数未应用，请检查后重试：${changes.value.map(f => f.label).join('、')}`
    } else {
      msg.value = `已应用 ${Object.keys(applied).length} 项，${res.persisted ? '已写入 config.yaml' : '仅当前进程生效'}`
    }
  } catch (e) {
    err.value = e.message
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div v-if="loading && !cfg" class="card">
    <div class="card-body">
      <span class="skeleton" style="display: block; width: 40%"></span>
      <span class="skeleton" style="display: block; width: 66%; margin-top: var(--sp-3)"></span>
    </div>
    <div class="empty sm">正在读取当前配置…</div>
  </div>

  <div v-else-if="err && !cfg" class="card">
    <div class="state-err" role="alert">
      <span class="strong">配置读取失败</span>
      <span class="small">{{ err }}</span>
    </div>
    <div class="empty">
      无法读取 /api/config。确认服务已启动、当前账号为管理员。
      <div style="margin-top: var(--sp-2)">
        <button class="btn sm" @click="reload">重试</button>
      </div>
    </div>
  </div>

  <template v-else-if="cfg">
    <div class="card config-actions">
      <div class="row wrap between">
        <div class="seg" role="group" aria-label="参数分组">
          <button v-for="g in groups" :key="g.key" :class="{ on: section === g.key }"
            :aria-pressed="section === g.key" @click="section = g.key">{{ g.label }}</button>
        </div>
        <div v-if="canWrite" class="row action-buttons">
          <span class="small dim" role="status">{{ changes.length ? changes.length + ' 项待应用' : '暂无更改' }}</span>
          <button class="btn ghost" :disabled="saving || !changes.length" @click="resetDraft">撤销</button>
          <button class="btn primary" :disabled="saving || !changes.length || !!invalid" @click="save">
            {{ saving ? '保存中…' : '应用配置' }}
          </button>
        </div>
        <span v-else class="tag neutral">只读</span>
      </div>
      <div v-if="canWrite" class="row wrap persist-row">
        <label class="row" for="cfg-persist">
          <input id="cfg-persist" type="checkbox" :disabled="saving" v-model="persist" />
          <span class="small">写入 config.yaml</span>
        </label>
        <span :class="persist ? 'warn-text small' : 'dim small'">{{ persistHint }}</span>
      </div>
      <div v-if="invalid" class="warn-text small" role="alert">{{ invalid.label }}的值无效，请检查数字和范围。</div>
      <div v-if="msg" class="ok-text small" role="status">{{ msg }}</div>
      <div v-if="err" class="err-text small" role="alert">{{ err }}</div>
    </div>
    <fieldset :disabled="!canWrite || saving" aria-label="运行参数">
    <!-- ① 循环门控 -->
    <div v-show="section === 'loop'" class="card tight">
      <div class="card-head">
        循环门控
        <span class="hint">每轮开始前检查，满足任一条件即停止</span>
      </div>
      <div class="card-body">
        <div class="grid grid-2">
          <div v-for="f in loopFields" :key="f.key">
            <label class="field" :for="`loop-${f.key}`">{{ f.label }}</label>
            <input
              :id="`loop-${f.key}`"
              v-model.number="cfg.loop[f.key]"
              type="number"
              :step="f.step"
              class="input"
            />
            <div class="field-hint">{{ f.hint }}</div>
          </div>
        </div>
      </div>
    </div>

    <!-- ② 检索策略 -->
    <div v-show="section === 'retrieval'" class="card tight">
      <div class="card-head">
        检索策略
        <span class="hint">改动会重建检索器</span>
      </div>
      <div class="card-body">
        <div class="grid grid-2">
          <div>
            <label class="field" for="rt-topk">返回条数 top_k</label>
            <input id="rt-topk" v-model.number="cfg.retrieval.top_k" type="number" min="3" max="30" class="input" />
            <div class="field-hint">{{ retrievalHints.top_k }}</div>
          </div>
          <div>
            <label class="field" for="rt-rrf">RRF k</label>
            <input id="rt-rrf" v-model.number="cfg.retrieval.rrf_k" type="number" class="input" />
            <div class="field-hint">{{ retrievalHints.rrf_k }}</div>
          </div>
          <div>
            <label class="field" for="rt-boost">条号加成</label>
            <input id="rt-boost" v-model.number="cfg.retrieval.article_boost" type="number" step="0.5" class="input" />
            <div class="field-hint">{{ retrievalHints.article_boost }}</div>
          </div>
        </div>

        <div class="divider"></div>

        <div class="switches">
          <label class="switch-row">
            <input id="rt-prior" type="checkbox" v-model="cfg.retrieval.domain_prior" />
            <span>
              <span class="small strong">编章软先验</span>
              <span class="field-hint">按问题识别出的编 / 章对召回加权，不做硬过滤。关掉后纯靠词法与向量排序。</span>
            </span>
          </label>
          <label class="switch-row">
            <input id="rt-vec" type="checkbox" v-model="cfg.retrieval.vector_enabled" />
            <span>
              <span class="small strong">向量检索（NVIDIA embed）</span>
              <span class="field-hint">语义召回通道。关闭后退回 BM25 + 条号，同义表述（「押金」vs「保证金」）会更难命中。</span>
            </span>
          </label>
          <label class="switch-row">
            <input id="rt-rr" type="checkbox" v-model="cfg.retrieval.rerank_enabled" />
            <span>
              <span class="small strong">NVIDIA 精排</span>
              <span class="field-hint">对融合候选做一次交叉编码重排。关闭后 Top-K 顺序由 RRF 决定，长条文容易掉出前列。</span>
            </span>
          </label>
        </div>

        <div class="banner info">
          向量与精排默认走 NVIDIA NIM，需在 .env 配置 NVIDIA_API_KEY 并先执行一次 ingest 建向量索引；
          无网络时可关闭退回 BM25-only（断网答辩就用这个组合）。
        </div>
      </div>
    </div>

    <!-- ③ 验收开关 -->
    <div v-show="section === 'verify'" class="card tight">
      <div class="card-head">
        验收开关
        <span class="hint">关闭即失去对应拦截能力，实验对照时使用</span>
      </div>
      <div class="card-body">
        <div class="grid grid-2">
          <div v-for="f in verifyFields" :key="f.key">
            <label class="field" :for="`vf-${f.key}`">{{ f.label }}</label>
            <label v-if="f.bool" class="switch-row">
              <input :id="`vf-${f.key}`" type="checkbox" v-model="cfg.verify[f.key]" />
              <span class="small" :class="cfg.verify[f.key] ? 'ok-text' : 'warn-text'">
                {{ cfg.verify[f.key] ? '启用' : '已关闭（能力回退）' }}
              </span>
            </label>
            <input v-else :id="`vf-${f.key}`" v-model.number="cfg.verify[f.key]" type="number" class="input" />
            <div class="field-hint">{{ f.hint }}</div>
          </div>
        </div>
      </div>
    </div>

    </fieldset>
  </template>
</template>

<style scoped>
.config-actions {
  padding: var(--sp-3) var(--sp-4);
  margin-bottom: var(--sp-3);
  position: sticky;
  top: var(--head-h);
  z-index: var(--z-content);
  box-shadow: var(--shadow-1);
}
.persist-row { gap: 0 var(--sp-4); }
fieldset { min-width: 0; padding: 0; border: 0; margin: 0; }
fieldset .card { margin: 0; }
fieldset input { scroll-margin-top: calc(var(--head-h) + 130px); }
@media (max-width: 720px) {
  .config-actions .seg, .action-buttons { width: 100%; }
  .config-actions .seg button { flex: 1; padding-inline: 3px; min-height: 40px; }
  .action-buttons { justify-content: space-between; gap: 4px; }
  .action-buttons button { padding-inline: 12px; min-height: 44px; }
  fieldset input { scroll-margin-top: calc(var(--head-h) + 220px); }
}
@media (max-height: 550px) {
  .config-actions { position: static; }
}
/* 只做版式，零色值：勾选项整行可点，并给出可折行的说明列 */
.switches { display: flex; flex-direction: column; gap: 4px; }

.switch-row {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  min-height: 34px;
  padding: 6px 0;
  cursor: pointer;
  color: var(--muted);
}
.switch-row > span {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  flex: 1;
}
.switch-row input[type="checkbox"] { margin-top: 3px; }
.switch-row .field-hint { margin-top: 1px; }

@media (max-width: 720px) {
  .switch-row { min-height: 44px; }
}
</style>
