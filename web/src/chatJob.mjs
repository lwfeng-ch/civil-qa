// The POST owns generation. Subscriptions only replay an existing job.
function newId() {
  if (globalThis.crypto.randomUUID) return globalThis.crypto.randomUUID()
  const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  return Array.from(bytes, (b, i) => ([4, 6, 8, 10].includes(i) ? '-' : '') + b.toString(16).padStart(2, '0')).join('')
}

export function connectChatJob(input, handlers, request) {
  let source, job, retryTimer
  let closed = false, cursor = 0, retries = 0
  const payload = input.job_id ? null : JSON.stringify({ ...input, request_id: newId() })
  const endpoint = id => '/chat/jobs/' + encodeURIComponent(id)
  const post = (url, body) => request(url, { method: 'POST', body })

  function close() {
    closed = true
    clearTimeout(retryTimer)
    source?.close()
  }

  function fail(message, code) {
    if (closed) return
    close()
    handlers.onError?.(message, code)
  }

  function finish(data) {
    if (closed) return
    close()
    handlers.onResult?.(data)
    handlers.onDone?.()
    // A receipt confirms processing by this client. It never means the person read it.
    post(endpoint(job.job_id) + '/ack').catch(() => handlers.onReceiptError?.())
  }

  function subscribe() {
    if (closed) return
    const stream = new EventSource('/api' + endpoint(job.job_id) + '/events?after=' + cursor,
      { withCredentials: true })
    source = stream
    stream.onmessage = e => {
      if (closed || stream !== source) return
      let msg
      try { msg = JSON.parse(e.data) } catch { reconnect(stream); return }
      const seq = Number(msg.seq ?? e.lastEventId)
      if (!Number.isSafeInteger(seq) || seq < 1 || seq <= cursor) return
      cursor = seq
      if (msg.type === 'event') handlers.onEvent?.(msg.event, msg.data)
      if (msg.type === 'result') finish(msg.data)
      if (msg.type === 'error') fail(msg.message || '作答未完成', msg.code)
    }
    stream.addEventListener('done', () => reconnect(stream))
    stream.onerror = () => reconnect(stream)
  }

  function receive(snapshot) {
    if (closed) return
    if (snapshot.status === 'completed' && snapshot.result) return finish(snapshot.result)
    if (snapshot.status === 'cancelled') return fail('本次作答已取消。', 'cancelled')
    if (snapshot.status === 'failed') return fail(snapshot.error?.message || '作答未完成', 'failed')
    subscribe()
  }

  function reconnect(stream) {
    if (closed || stream !== source) return
    stream.close()
    source = null
    if (++retries > 3) return fail('暂时无法接收进度，可重新连接本次作答。', 'disconnected')
    handlers.onReconnecting?.()
    retryTimer = setTimeout(() => {
      if (closed) return
      request(endpoint(job.job_id)).then(receive).catch(e => {
        if (e.status === 404) fail('任务已过期，请到历史会话查看。', 'expired')
        else if (!closed) subscribe()
      })
    }, 500 * retries)
  }

  async function start() {
    if (input.job_id) return request(endpoint(input.job_id))
    try {
      return await post('/chat/jobs', payload)
    } catch (e) {
      // A lost HTTP response must not create a second request or bill twice.
      if (e instanceof TypeError && !closed) return post('/chat/jobs', payload)
      throw e
    }
  }
  const ready = start()
  ready.then(snapshot => {
    if (closed) return
    job = snapshot
    handlers.onStart?.(job.session_id, job.job_id)
    receive(job)
  }).catch(e => {
    if (input.job_id && (!e.status || e.status >= 500)) {
      fail('恢复进度暂时失败，请重新连接原任务。', 'disconnected')
    } else {
      fail(e.status ? e.message : '暂时无法连接服务，请稍后重试。', e.code)
    }
  })
  return {
    close,
    async cancel() {
      const snapshot = await ready
      if (closed) return
      const reply = await post(endpoint(snapshot.job_id) + '/cancel')
      if (closed) return
      if (reply.status === 'cancelled') fail('本次作答已取消。', 'cancelled')
      else if (reply.status === 'completed') receive(await request(endpoint(snapshot.job_id)))
      return reply
    }
  }
}
