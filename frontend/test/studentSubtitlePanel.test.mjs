import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate as settle } from 'node:timers/promises'
import { effectScope, reactive } from 'vue'

import { ApiError } from '../src/api.ts'
import { listPublishedSubtitles } from '../src/studentSubtitleApi.ts'
import { formatSubtitleTime, useSubtitlePanel } from '../src/useSubtitlePanel.ts'

const courseId = '11111111-1111-4111-8111-111111111111'
const videoId = '22222222-2222-4222-8222-222222222222'
const otherId = '22222222-2222-4222-8222-222222222223'
const first = {
  segment_id: '44444444-4444-4444-8444-444444444441', sequence_no: 1,
  text: '这一节讲有限差分法。', start_seconds: 0, end_seconds: 5.5,
  ai_generated: true, confirmation: 'confirmed',
}
const second = {
  ...first, segment_id: '44444444-4444-4444-8444-444444444442', sequence_no: 2,
  text: '用相邻网格点近似导数。', start_seconds: 5.5, end_seconds: 12.25,
}
const path = `/api/courses/${courseId}/videos/${videoId}/subtitle-segments`
const positionPath = id => `/api/courses/${courseId}/videos/${videoId}/subtitle-segments/${id}/position`
const list = (items = [first, second], video_id = videoId) => Response.json({ video_id, items })
const position = ({ segment_id, start_seconds }) => Response.json({ segment_id, start_seconds })
const failure = (status, code) => Response.json({ detail: { code } }, { status })

test('listPublishedSubtitles 使用同源 GET /subtitle-segments 并保留取消信号', async t => {
  const signal = new AbortController().signal
  const fetch = t.mock.method(globalThis, 'fetch', async () => list())
  assert.deepEqual(await listPublishedSubtitles(courseId, videoId, signal), [first, second])
  assert.deepEqual(fetch.mock.calls.map(call => call.arguments), [
    [path, { method: 'GET', cache: 'no-store', signal }],
  ])
})

test('listPublishedSubtitles 拦截非法路径参数与已取消请求', async t => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => list())
  const signal = new AbortController().signal
  for (const ids of [['..', videoId], [courseId, '../other']]) {
    await assert.rejects(listPublishedSubtitles(...ids, signal), { status: 422 })
  }
  await assert.rejects(listPublishedSubtitles(courseId, videoId, AbortSignal.abort()), { name: 'AbortError' })
  assert.equal(fetch.mock.callCount(), 0)
})

test('listPublishedSubtitles 拒绝跨视频、未确认、非法时间、空文本、重复或乱序数据，保留合法同起点顺序', async t => {
  const sameStart = { ...second, start_seconds: 0 }
  const fetch = t.mock.method(globalThis, 'fetch', async () => list([first, sameStart]))
  const read = () => listPublishedSubtitles(courseId, videoId, new AbortController().signal)
  assert.deepEqual(await read(), [first, sameStart])
  for (const response of [
    list([first], otherId), list(null), list([first, first]), list([second, first]), list([sameStart, first]),
    ...[
      { video_id: otherId }, { confirmation: 'pending' }, { segment_id: '..' }, { sequence_no: 0 },
      { start_seconds: -1 }, { end_seconds: 0 }, { end_seconds: first.start_seconds },
      { start_seconds: '0' }, { text: '   ' }, { text: '含\0空字符' }, { ai_generated: 'true' },
    ].map(change => list([{ ...first, ...change }])),
  ]) {
    fetch.mock.mockImplementation(async () => response)
    await assert.rejects(read(), /字幕|视频/)
  }
})

async function mountPanel(t, respond, isCurrentSession = () => true) {
  const fetch = t.mock.method(globalThis, 'fetch', respond)
  const openPosition = t.mock.fn(async () => {})
  const unavailable = t.mock.fn()
  const denied = t.mock.fn()
  const props = reactive({
    courseId, video: { id: videoId, title: '数值分析', durationSeconds: 20 }, currentTime: null,
    isCurrentSession, openPosition,
  })
  const scope = effectScope()
  t.after(() => scope.stop())
  const panel = scope.run(() => useSubtitlePanel(props, denied, unavailable))
  await settle()
  return { ...panel, props, fetch, openPosition, unavailable, denied, scope }
}

test('formatSubtitleTime 保留毫秒精度并按左闭右开高亮当前字幕，交叠时优先靠后片段', async t => {
  assert.equal(formatSubtitleTime(0), '0:00')
  assert.equal(formatSubtitleTime(5.5), '0:05.500')
  assert.equal(formatSubtitleTime(62), '1:02')
  const overlapping = {
    ...second, start_seconds: 4, end_seconds: 10,
  }
  const p = await mountPanel(t, async () => list([first, overlapping]))
  for (const [time, id] of [
    [null, undefined], [0, first.segment_id], [3.999, first.segment_id],
    [4, overlapping.segment_id], [9.999, overlapping.segment_id], [10, undefined],
  ]) {
    p.props.currentTime = time
    assert.equal(p.activeId.value, id)
  }
})

test('点击字幕走定位接口获取最新起点，起点变化时重读字幕列表', async t => {
  const revised = { ...second, start_seconds: 6.25, text: '修订后的字幕' }
  let reads = 0
  const p = await mountPanel(t, async url =>
    url === path ? list([first, reads++ ? revised : second]) : position(revised))
  assert.equal(p.state.value, 'ready')
  await p.locate(second.segment_id)
  assert.equal(p.fetch.mock.calls[1].arguments[0], positionPath(second.segment_id))
  assert.deepEqual(p.openPosition.mock.calls[0].arguments.slice(0, 2), [videoId, 6.25])
  assert.deepEqual(p.subtitles.value, [first, revised])
})

test('定位遇 TARGET_NOT_FOUND 刷新字幕，VIDEO_NOT_FOUND 触发 unavailable，409/422 不可重试，503 可重试', async t => {
  const p = await mountPanel(t, async () => list())
  p.fetch.mock.mockImplementation(async url =>
    url === path ? list([first]) : failure(404, 'TARGET_NOT_FOUND'))
  await p.locate(second.segment_id)
  assert.equal(p.state.value, 'ready')
  assert.equal(p.notice.value, '该视频或内容暂不可用，已刷新字幕列表')
  assert.deepEqual(p.subtitles.value, [first])

  p.fetch.mock.mockImplementation(async () => failure(409, 'INVALID_POSITION'))
  await p.locate(first.segment_id)
  assert.equal(p.positionError.value?.message, '时间点无效，无法跳转')
  assert.equal(p.positionError.value?.retryable, false)

  p.fetch.mock.mockImplementation(async () => failure(422, 'INVALID_REQUEST'))
  await p.locate(first.segment_id)
  assert.equal(p.positionError.value?.message, '定位参数有误，请刷新')
  assert.equal(p.positionError.value?.retryable, false)

  p.fetch.mock.mockImplementation(async () => failure(503, 'VIDEO_SERVICE_UNAVAILABLE'))
  await p.locate(first.segment_id)
  assert.equal(p.positionError.value?.message, '视频暂不可用，请稍后重试')
  assert.equal(p.positionError.value?.retryable, true)

  p.fetch.mock.mockImplementation(async () => failure(404, 'VIDEO_NOT_FOUND'))
  await p.locate(first.segment_id)
  assert.equal(p.state.value, 'unavailable')
  assert.deepEqual(p.subtitles.value, [])
  assert.equal(p.unavailable.mock.calls[0].arguments[0], videoId)
})

test('加载失败可重试，401/403 清空字幕并回调 onDenied', async t => {
  const p = await mountPanel(t, async () => failure(503, 'VIDEO_SERVICE_UNAVAILABLE'))
  assert.equal(p.state.value, 'failed')
  assert.deepEqual(p.subtitles.value, [])

  p.fetch.mock.mockImplementation(async () => list([]))
  await p.load()
  assert.equal(p.state.value, 'ready')
  assert.deepEqual(p.subtitles.value, [])

  p.fetch.mock.mockImplementation(async () => failure(403, 'FORBIDDEN'))
  await p.load()
  assert.equal(p.state.value, 'denied')
  assert.deepEqual(p.subtitles.value, [])
  assert.equal(p.denied.mock.calls[0].arguments[0], 403)
})

test('切换视频取消在途请求，迟到响应不污染当前字幕列表', async t => {
  const resolvers = new Map()
  const p = await mountPanel(t, async url => new Promise(resolve => {
    resolvers.set(url, resolve)
  }))
  assert.equal(p.state.value, 'loading')
  const secondPath = `/api/courses/${courseId}/videos/${otherId}/subtitle-segments`
  p.props.video = { id: otherId, title: '第二讲', durationSeconds: 30 }
  await settle()
  assert.equal(p.fetch.mock.calls[0].arguments[1].signal.aborted, true)
  resolvers.get(secondPath)(list([second], otherId))
  resolvers.get(path)(list([first], videoId))
  await settle()
  assert.deepEqual(p.subtitles.value, [second])
})

test('会话失效时清空状态并触发 onDenied(401)', async t => {
  let active = true
  const p = await mountPanel(t, async () => list(), () => active)
  assert.deepEqual(p.subtitles.value, [first, second])
  active = false
  await p.load()
  assert.equal(p.state.value, 'denied')
  assert.deepEqual(p.subtitles.value, [])
  assert.equal(p.denied.mock.calls[0].arguments[0], 401)
  assert.equal(p.openPosition.mock.callCount(), 0)
})

test('openPosition 抛 409 INVALID_POSITION 时提示时间点无效且不可重试', async t => {
  const p = await mountPanel(t, async url => url === path ? list() : position(first))
  p.openPosition.mock.mockImplementation(async () => { throw new ApiError(409, 'INVALID_POSITION') })
  await p.locate(first.segment_id)
  assert.equal(p.positionError.value?.message, '时间点无效，无法跳转')
  assert.equal(p.positionError.value?.retryable, false)
})

test('locate 同步触发 onLocateStart，cancelLocate 仅中止在途定位而不中止字幕加载', async t => {
  const events = []
  const posGate = Promise.withResolvers()
  const loadGate = Promise.withResolvers()
  let loadCalls = 0
  const p = await mountPanel(t, async url => {
    if (url === path) return loadCalls++ === 0 ? list() : loadGate.promise
    return posGate.promise
  })
  p.props.onLocateStart = () => events.push('start')
  const locatePromise = p.locate(first.segment_id)
  events.push('after-call')
  assert.deepEqual(events, ['start', 'after-call'])
  const locateSignal = p.fetch.mock.calls.at(-1).arguments[1].signal
  p.cancelLocate()
  assert.equal(locateSignal.aborted, true)
  assert.equal(p.locating.value, '')
  posGate.resolve(position(first))
  await locatePromise
  assert.equal(p.openPosition.mock.callCount(), 0)

  const reloadPromise = p.load()
  const loadSignal = p.fetch.mock.calls.at(-1).arguments[1].signal
  p.cancelLocate()
  assert.equal(loadSignal.aborted, false)
  loadGate.resolve(list([second]))
  await reloadPromise
  assert.equal(p.state.value, 'ready')
  assert.deepEqual(p.subtitles.value, [second])
})
