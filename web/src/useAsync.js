/**
 * 异步请求的通用状态机。
 *
 * 为什么需要它：改造前 17 个视图各自手写 `loading / err / data` 三件套，
 * 于是出现了「有的页面把 loading 忘在 finally 外面」「有的页面错误只 console」
 * 这类不一致。这里把「取数 → 成功 / 失败 → 是否仍在飞」统一成一份实现，
 * 各页只描述「取什么」，不描述「怎么兜错」。
 *
 * 用法：
 *   const { data, err, loading, run } = useAsync(() => api.stats(), null)
 *   onMounted(run)
 *   run({ silent: true })   // 轮询刷新时不闪「加载中」
 *
 * 约定：
 * - 抛出的 AuthError 不吞：它是「该跳登录」的信号，api.js 已经负责跳转，
 *   这里保持 err 有值即可，不重复弹提示。
 * - 并发调用时只认最后一次：轮询与手动刷新同时发生不会出现旧数据覆盖新数据。
 */
import { ref, shallowRef } from 'vue'

export function useAsync(fetcher, initial = null, { onError } = {}) {
  const data = shallowRef(initial)
  const err = ref('')
  const loading = ref(false)
  const loaded = ref(false)
  // 用「代数」而不是布尔取消标记：后发请求直接让先发的结果失效
  let gen = 0

  async function run(opts = {}) {
    const { silent = false, arg } = opts
    const mine = ++gen
    if (!silent) loading.value = true
    err.value = ''
    try {
      const res = await fetcher(arg)
      if (mine !== gen) return data.value
      data.value = res
      loaded.value = true
      return res
    } catch (e) {
      if (mine !== gen) return data.value
      err.value = e?.message || String(e)
      if (onError) onError(e)
      return data.value
    } finally {
      if (mine === gen) loading.value = false
    }
  }

  function reset() {
    gen++
    data.value = initial
    err.value = ''
    loading.value = false
    loaded.value = false
  }

  return { data, err, loading, loaded, run, reset }
}

/**
 * 两个时代（毫秒）之间的「到目前为止」实时秒数计数器。
 *
 * 为什么不用 setInterval 推一个 ref 到模板里：那会让整个组件树每 200ms 重渲染一次。
 * 这里把 interval 折成一个只被「当前正在跑的那一条消息」读的 ref，
 * 页面其余部分不加渲染依赖。
 */
export function useTicker(intervalMs = 200) {
  const now = ref(Date.now())
  let timer = null

  function start() {
    if (timer) return
    now.value = Date.now()
    timer = setInterval(() => { now.value = Date.now() }, intervalMs)
  }
  function stop() {
    if (timer) { clearInterval(timer); timer = null }
  }
  const running = () => Boolean(timer)
  return { now, start, stop, running }
}
