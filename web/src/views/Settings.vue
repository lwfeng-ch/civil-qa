<script setup>
/**
 * 参数配置。
 *
 * 结构：三组开关各自成卡（循环门控 / 检索策略 / 验收开关），底部一条保存条。
 *
 * 改造点（信息层级）：
 *   - 每个字段都补一行 `.field-hint`，说清「值变大 / 变小意味着什么」。
 *     尤其是预算类与门控阈值：改造前只有一个 input 和数字，调参全靠猜，
 *     而这几项直接决定「更早停机」还是「更多轮次」——写反了会互相抵消。
 *   - 字段不再用 `.grid-3`（≤720px 会挤成一列长表单），改用 `.grid-2`：
 *     两列在中等宽度仍然可读，窄屏才落成一列。
 *   - 错误与成功状态用 `.state-err` / `.banner.info`，不用内联色。
 */
import { onMounted, ref, computed } from 'vue'
import { api } from '../api'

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

async function reload() {
  err.value = ''
  loading.value = true
  try {
    cfg.value = await api.config()
  } catch (e) {
    err.value = e.message
  } finally {
    loading.value = false
  }
}

onMounted(reload)

const persistHint = computed(() => persist.value
  ? '写入后 config.yaml 里的注释会丢失（YAML dump 不保留注释）。'
  : '不勾选时只改当前进程，重启即失效。')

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
    <!-- ① 循环门控 -->
    <div class="card tight">
      <div class="card-head">
        循环门控
        <span class="hint">每轮开头评估，首个触发者定生死</span>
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
    <div class="card tight" style="margin-top: var(--sp-3)">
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
    <div class="card tight" style="margin-top: var(--sp-3)">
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

    <!-- ④ 保存条 -->
    <div class="card" style="margin-top: var(--sp-3)">
      <div class="row wrap">
        <label class="switch-row" for="cfg-persist">
          <input id="cfg-persist" type="checkbox" v-model="persist" />
          <span class="small">写入 config.yaml</span>
        </label>
        <span class="spacer"></span>
        <button class="btn primary" :disabled="saving" @click="save">
          {{ saving ? '保存中…' : '应用配置' }}
        </button>
      </div>
      <div class="field-hint">{{ persistHint }}</div>

      <div v-if="msg" class="banner info" role="status" style="margin-top: var(--sp-2)">{{ msg }}</div>
      <div v-if="err" class="state-err" role="alert" style="margin-top: var(--sp-2)">
        <span class="strong">保存失败</span>
        <span class="small">{{ err }}</span>
      </div>
    </div>
  </template>
</template>

<style scoped>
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
