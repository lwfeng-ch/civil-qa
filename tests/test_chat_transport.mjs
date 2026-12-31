import assert from 'node:assert/strict'
import test from 'node:test'
import { connectChatJob } from '../web/src/chatJob.mjs'

const flush = () => new Promise(resolve => setImmediate(resolve))
const job = { job_id: 'local-123', session_id: 's1', status: 'running' }
const data = { message_id: 71, status: 'passed', answer: '原答复', session_id: 's1' }

function harness(t) {
  const streams = [], received = [], errors = [], events = []
  const handlers = {
    onEvent: name => events.push(name),
    onResult: result => received.push(result),
    onError: (text, code) => errors.push(code)
  }
  const prior = globalThis.EventSource
  t.after(() => { globalThis.EventSource = prior })
  globalThis.EventSource = class {
    constructor(url) { this.url = url; streams.push(this) }
    close() { this.closed = true }
    addEventListener(name, fn) { this[name] = fn }
    emit(msg) { this.onmessage({ data: JSON.stringify(msg) }) }
  }
  return { handlers, streams, received, errors, events }
}

test('创建正文无查询参数，丢包重试复用同一编号，结果仅交付和确认一次', async t => {
  const { streams, received, handlers, events } = harness(t)
  const records = []
  const request = async (url, options) => {
    records.push([url, options])
    if (records.length === 1) throw new TypeError('reset')
    return job
  }
  connectChatJob({ question: '甲和乙的合同如何履行？', session_id: '' }, handlers, request)
  await flush()
  assert.equal(records.length, 2)
  assert.equal(records[0][1].body, records[1][1].body)
  const body = JSON.parse(records[0][1].body)
  assert.match(body.request_id, /^[a-f0-9-]{36}$/)
  assert.equal(body.question, '甲和乙的合同如何履行？')
  assert.equal(records[0][0], '/chat/jobs')
  assert.equal(records[0][1].method, 'POST')
  const s = streams[0]
  assert.equal(s.url, '/api/chat/jobs/local-123/events?after=0')
  s.emit({ type: 'event', event: 'search', seq: 1 })
  s.emit({ type: 'event', event: 'search', seq: 1 })
  s.emit({ type: 'result', seq: 2, data })
  s.emit({ type: 'result', seq: 2, data })
  assert.deepEqual(received, [data])
  assert.deepEqual(events, ['search'])
  assert.equal(records.length, 3)
  assert.equal(records[2][0], '/chat/jobs/local-123/ack')
})

test('刷新后仅查已有任务；取消与迟到结果不会同时成功', async t => {
  const { handlers, streams, errors, received } = harness(t)
  const urls = []
  const stream = connectChatJob({ job_id: job.job_id }, handlers, async url => {
    urls.push(url)
    return url.endsWith('/cancel') ? { ...job, status: 'cancelled' } : job
  })
  await flush()
  await stream.cancel()
  streams[0].emit({ type: 'result', seq: 1, data })
  assert.deepEqual(urls, ['/chat/jobs/local-123', '/chat/jobs/local-123/cancel'])
  assert.deepEqual(errors, ['cancelled'])
  assert.equal(received.length, 0)
})

test('关闭页面与取消请求分开处理，已关闭的订阅不会发送回执', async t => {
  const { handlers, received, streams } = harness(t)
  const requests = []
  const watch = connectChatJob({ question: '测试问题' }, handlers, async url => {
    requests.push(url)
    return job
  })
  await flush()
  watch.close()
  streams[0].emit({ type: 'result', data, seq: 2 })
  assert.deepEqual(received, [])
  assert.deepEqual(requests, ['/chat/jobs'])
})

test('断线后按上次事件位置恢复，不重新发起生成', async t => {
  const { handlers, streams, received, events } = harness(t)
  const requests = []
  connectChatJob({ question: '示例' }, handlers, async url => { requests.push(url); return job })
  await flush()
  streams[0].emit({ type: 'event', event: 'intent', seq: 1 })
  streams[0].onerror()
  await new Promise(resolve => setTimeout(resolve, 650))
  assert.equal(streams.length, 2)
  assert.equal(streams[1].url, '/api/chat/jobs/local-123/events?after=1')
  streams[0].emit({ type: 'event', event: 'stale', seq: 2 })
  streams[1].emit({ type: 'result', data, seq: 2 })
  assert.deepEqual(events, ['intent'])
  assert.deepEqual(received, [data])
  assert.equal(requests.filter(u => u === '/chat/jobs').length, 1)
})

test('原任务在断网期间允许再次恢复，已就绪的快照只确认一次', async t => {
  const { handlers, received, errors, streams } = harness(t)
  const calls = []
  const request = async url => {
    calls.push(url)
    if (calls.length === 1) throw new TypeError('offline')
    return { ...job, status: 'completed', result: data }
  }
  connectChatJob({ job_id: job.job_id }, handlers, request)
  await flush()
  assert.deepEqual(errors, ['disconnected'])
  connectChatJob({ job_id: job.job_id }, handlers, request)
  await flush()
  assert.equal(streams.length, 0)
  assert.deepEqual(received, [data])
  assert.deepEqual(calls, ['/chat/jobs/local-123', '/chat/jobs/local-123', '/chat/jobs/local-123/ack'])
})
