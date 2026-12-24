<script setup>
import { computed, ref } from 'vue'
import { categoryLabel, chartSamples, codeLabel, percentage, searchLabel } from '../evalState.mjs'
const props = defineProps({ run: Object, summary: Object, trend: Array, rows: Array })
const emit = defineEmits(['select'])
const hovered = ref(null)
const tickDate = ts => new Date(ts * 1000).toLocaleDateString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
const plots = computed(() => {
  const s = props.summary, counts = s.denominators || {}
  const group = (groups, isType) => Object.entries(groups || {}).map(([name, record]) => ({
    name: isType ? categoryLabel(name, props.rows.some(r => r.category === name && r.multi)) : name,
    value: record.ok_rate, count: record.ok_rate_denominator, display: percentage(record.ok_rate),
    extra: `验收通过 ${percentage(record.pass_rate)}，共 ${record.n} 题`
  }))
  const frequency = values => Object.entries(values || {}).filter(([, n]) => n).map(([name, n]) => ({ code: name, name: codeLabel(name), value: n / s.n, count: s.n, display: `${n} 题` }))
  return [ ['题型 · 综合合格率', group(s.by_category, true)], ['难度 · 综合合格率', group(s.by_level, false)],
    ['答案状态', frequency(s.answer_status_counts)], ['失败类型 · 一题可多因', frequency(s.defect_counts)],
    ['引用与要点', [['引用准确度',s.citation_precision, counts.precision], ['引用覆盖度',s.citation_recall, counts.recall], ['要点覆盖率',s.key_point_rate, counts.key_point_rate]].map(([name,value,count]) => ({ name,value,count,display:percentage(value) }))]
  ]
})
const health = computed(() => props.summary.retrieval_health_counts || { unknown: props.summary.n })
const comparison = r => r.comparison_note || (r.comparable === true ? '同条件' : '缺少比较依据')
const points = computed(() => props.trend.map((r,i) => ({ ...r, x: 56 + i * 410 / Math.max(props.trend.length-1,1),
  y: 145 - (r.overall_ok_rate ?? 0) * 128, text: `${new Date(r.finished_at*1000).toLocaleString()} · ${r.model} · ${percentage(r.overall_ok_rate)}（${r.n_ok_rate_denominator} 题） · ${comparison(r)}` })))
const segments = computed(() => points.value.slice(1).flatMap((b,i) => {
  const a = points.value[i]
  return a.comparable && b.comparable && a.overall_ok_rate != null && b.overall_ok_rate != null ? [{ a,b }] : []
}))
</script>
<template>
  <p v-if="!summary.n" class="ev-panel">本批次还没有已完成题目。</p>
  <template v-else>
    <div class="ev-stats">
      <section class="ev-panel" v-for="[name,value,count] in [['综合合格率', percentage(summary.overall_ok_rate),summary.n_ok_rate_denominator], ['验收通过率', percentage(summary.completion_rate),summary.n], ['执行失败率',percentage(summary.execution_failure_rate),summary.n], ['平均耗时（秒）', summary.avg_elapsed,summary.denominators.elapsed],['平均轮次',summary.avg_rounds,summary.denominators.rounds], ['平均 Token',summary.avg_tokens,summary.denominators.tokens]]" :key="name">
        <small>{{ name }}</small><strong>{{ value ?? '—' }}</strong><small>样本 {{ count }} 题</small>
      </section>
    </div>
    <section class="ev-panel">
      <h3>检索与引用</h3>
      <p>已提交 {{ summary.n }} 题。检索情况按题统计，任一轮降级即计入曾降级。</p>
      <p class="ev-health"><span v-for="(n, key) in health" :key="key">{{ searchLabel(key) }} {{ n }} 题</span></p>
      <p v-if="summary.n_attribution_calibrated">新版归因覆盖 {{ summary.n_attribution_calibrated }} 题，其中 {{ summary.n_stripped_items }} 题已剔除悬空引用，共 {{ summary.n_stripped_refs }} 处。</p>
      <p v-if="summary.attribution_version !== 'v2'" class="ev-hint">旧判定按原样保留，相关题目的引用修正未单列。</p>
    </section>
    <div class="ev-plots">
      <section v-for="[title,values] in plots" :key="title" class="ev-panel">
        <h3>{{ title }}</h3><p v-if="!chartSamples(values).length" class="ev-hint">暂无有效样本</p>
        <table v-if="values.length"><thead><tr><th>分组</th><th>数值</th><th>分母</th></tr></thead><tbody>
          <tr tabindex="0" v-for="item in values" :key="item.code || item.name"><td :title="item.code">{{ item.name }}</td><td><span class="ev-bar" v-if="item.value != null" :style="{ width: `${100 * item.value}%` }"></span>{{ item.display }}<span role="tooltip" class="ev-tip">{{ item.extra || `${item.code || item.name} · ${item.display} / ${item.count} 题` }}</span></td><td>{{ item.count }}</td></tr>
        </tbody></table>
      </section>
      <section class="ev-panel">
        <h3>历史综合合格率</h3>
        <p class="ev-hint">展示同题集版本、方式与驱动的已完成批次。仅连接与选中批次条件一致的相邻记录。</p>
        <p v-if="!segments.length" class="ev-hint">暂无可连线的相邻批次。可在数据表中查看各批次的比较条件。</p>
        <svg v-else viewBox="0 0 488 184" aria-label="按完成时间排序的综合合格率" @mouseleave="hovered = null">
          <g v-for="(tick, i) in [100, 50, 0]" :key="tick">
            <line x1="56" x2="466" :y1="17 + i*64" :y2="17 + i*64" stroke="var(--line)"/>
            <text x="46" :y="22 + i*64" text-anchor="end" fill="var(--muted)">{{ tick }}%</text>
          </g>
          <text x="56" y="174" fill="var(--muted)">{{ tickDate(points[0].finished_at) }}</text>
          <text x="466" y="174" text-anchor="end" fill="var(--muted)">{{ tickDate(points.at(-1).finished_at) }}</text>
          <line v-for="{a,b} in segments" :key="b.id" :x1="a.x" :y1="a.y" :x2="b.x" :y2="b.y" stroke="var(--ev-series)" stroke-width="2"/>
          <line v-if="hovered" :x1="hovered.x" :x2="hovered.x" y1="6" y2="151" stroke="var(--muted)" stroke-dasharray="4"/>
          <g v-for="point in points.filter(p=>p.overall_ok_rate != null)" :key="point.id" tabindex="0" role="button" :aria-label="point.text" @click="emit('select',point.id)" @keydown.enter="emit('select',point.id)" @keydown.space.prevent="emit('select',point.id)" @focus="hovered=point" @blur="hovered=null" @mouseenter="hovered=point">
            <circle :cx="point.x" :cy="point.y" r="6" fill="var(--ev-series)" stroke="var(--panel)" stroke-width="2"/>
            <circle :cx="point.x" :cy="point.y" r="12" fill="transparent"/>
          </g>
        </svg>
        <p v-if="hovered" role="tooltip">{{ hovered.text }}</p>
        <details v-if="points.length"><summary>查看批次数据表</summary><div class="ev-scroll"><table><thead><tr><th>批次</th><th>时间、模型、合格率（分母）与比较条件</th></tr></thead><tbody>
          <tr v-for="point in points" :key="point.id"><td><button class="btn" @click="emit('select',point.id)">{{ point.id.slice(0,8) }}</button></td><td>{{ point.text }}</td></tr>
        </tbody></table></div></details>
      </section>
    </div>
  </template>
</template>
<style scoped>
.ev-health { display:flex; flex-wrap:wrap; gap:6px 18px }
.ev-plots { display:grid; gap:14px; grid-template-columns:repeat(auto-fit,minmax(min(360px,100%),1fr)) }
.ev-plots table { table-layout:fixed }
.ev-plots td { white-space:normal; position:relative; overflow-wrap:anywhere }
.ev-plots th:last-child { width:64px }
.ev-bar { display:block; background:var(--ev-series); height:7px; border-radius:0 4px 4px 0; margin:4px 0 }
.ev-tip { display:none; position:absolute; bottom:100%; left:0; z-index:1; padding:6px; background:var(--panel); border:1px solid var(--line); border-radius:5px; font-size:12px }
tr:hover .ev-tip,tr:focus .ev-tip { display:block }
svg { display:block; width:100% }
g[role=button] { cursor:pointer }
svg text { font-size:15px }
@media (forced-colors:active), print { .ev-bar { border-bottom:4px solid currentColor } }
</style>
