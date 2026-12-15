<script setup>
/**
 * 一条链路 = 一行。三个页面（指标看板「最近链路」、调用链路列表、会话详情「本会话链路」）
 * 共用同一份行模板：改造前同一张表被复制了两份，列宽、状态色、可点区域已经开始各自漂移，
 * 第三份再抄下去就会变成「同一个后端字段，三种展示口径」。
 *
 * 为什么行本身是唯一的控件、而不是在单元格里再嵌一个 <router-link>：
 * 整行可点 + 键盘 Enter 已经是「进详情」的完整路径，再叠一个同名链接会多出一个
 * tab 停靠点、且被读屏重复朗读；需要复制链接时，浏览器右键「复制链接地址」在整行上仍可用。
 */
import { computed } from 'vue'
import { KIND_LABEL, fmtInt, fmtMs, fmtTime, shortId, statusMeta } from '../api'

const props = defineProps({
  // 后端 trace 行（list_traces / traces_for_session 的字段集合，字段名照抄，不做前端换算）
  t: { type: Object, required: true },
  // 可选：列表页传入本页最大耗时，用于画相对耗时条；不传则不画（如「最近链路」紧凑表）
  maxLatency: { type: Number, default: 0 }
})
const emit = defineEmits(['open'])

const tokens = computed(() => (props.t.tokens_in || 0) + (props.t.tokens_out || 0))
const kindLabel = computed(() => KIND_LABEL[props.t.kind] || props.t.kind || '—')
// 只在确实给了分母时才画条：0 会让所有条都满格，反而误导
const barPct = computed(() => (props.maxLatency > 0 ? ((props.t.latency_ms || 0) / props.maxLatency) * 100 : 0))
</script>

<template>
  <tr
    class="rowlink"
    tabindex="0"
    :title="`打开链路 ${t.id} 的详情`"
    @click="emit('open', t)"
    @keydown.enter.prevent="emit('open', t)"
  >
    <td class="mono">{{ shortId(t.id) }}</td>
    <td><span class="tag neutral">{{ kindLabel }}</span></td>
    <td class="strong clip" :title="t.question || ''">{{ t.question || '—' }}</td>
    <td>
      <span class="tag" :class="statusMeta(t.status).cls">{{ statusMeta(t.status).text }}</span>
      <span v-if="t.gate" class="tag warn">{{ t.gate }}</span>
    </td>
    <td class="num">{{ t.rounds ?? '—' }}</td>
    <td class="num">{{ t.external_calls ?? '—' }}</td>
    <td class="num">{{ fmtInt(tokens) }}</td>
    <td class="num nowrap">
      <span v-if="maxLatency > 0" class="meter">
        <span class="bar-track">
          <span class="bar-fill" :style="{ width: barPct + '%' }"></span>
        </span>
        <span class="val">{{ fmtMs(t.latency_ms) }}</span>
      </span>
      <template v-else>{{ fmtMs(t.latency_ms) }}</template>
    </td>
    <td class="mono small dim nowrap">{{ fmtTime(t.started_at) }}</td>
  </tr>
</template>

<style scoped>
/* .meter 的 .val 最小宽度 52px 是按「百分比」定的，读毫秒时 "1.24 s" 会被切；
   表格里只需要它把数字右对齐，这里把下限收窄到内容宽度。 */
.meter { justify-content: flex-end; }
.meter .val { min-width: 0; }
.meter .bar-track { min-width: 56px; }
/* comps.css 的 .bar-track / .bar-fill 是按 div 设计的；这里为了能放进 <td> 用了 span，
   必须显式块级化 —— 内联元素会忽略 width/height，条会整条消失。 */
.meter .bar-track,
.meter .bar-fill { display: block; }
</style>
