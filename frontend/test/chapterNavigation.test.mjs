import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate as settle } from 'node:timers/promises'
import { effectScope, reactive } from 'vue'

import { ApiError } from '../src/api.ts'
import { getChapterPosition, listPublishedChapters } from '../src/chapterApi.ts'
import { formatChapterTime, useChapterNavigation } from '../src/useChapterNavigation.ts'

const courseId = '11111111-1111-4111-8111-111111111111'
const videoId = '22222222-2222-4222-8222-222222222222'
const otherId = '22222222-2222-4222-8222-222222222223'
const first = {
  chapter_id: '33333333-3333-4333-8333-333333333331', sequence_no: 1,
  title: '网格', summary: '划分计算区域。', start_seconds: 0, end_seconds: 300,
  ai_generated: true, confirmation: 'confirmed',
}
const second = {
  ...first, chapter_id: '33333333-3333-4333-8333-333333333332', sequence_no: 2,
  title: '差分法', summary: '用相邻网格点的函数值近似导数。', start_seconds: 300, end_seconds: 620.5,
}
const path = `/api/courses/${courseId}/videos/${videoId}/chapters`
const list = (items = [first, second], video_id = videoId) => Response.json({ video_id, items })
const position = ({ chapter_id, start_seconds }) => Response.json({ chapter_id, start_seconds })
const failure = (status, code) => Response.json({ detail: { code } }, { status })

test('目录与定位使用同源 GET，保留请求取消信号，只按稳定 ID 查询最新起点', async t => {
  const signal = new AbortController().signal
  const fetch = t.mock.method(globalThis, 'fetch', async url =>
    url === path ? list() : position({ ...second, start_seconds: 301.125 }))
  assert.deepEqual(await listPublishedChapters(courseId, videoId, signal), [first, second])
  assert.equal(await getChapterPosition(courseId, videoId, second.chapter_id, signal), 301.125)
  const options = { method: 'GET', cache: 'no-store', signal }
  assert.deepEqual(fetch.mock.calls.map(call => call.arguments), [
    [path, options], [`${path}/${second.chapter_id}/position`, options],
  ])
})

test('非法路径参数或已取消的请求不访问后端', async t => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => list())
  const signal = new AbortController().signal
  for (const ids of [['..', videoId], [courseId, '../other']]) {
    await assert.rejects(listPublishedChapters(...ids, signal), { status: 422 })
    await assert.rejects(getChapterPosition(...ids, first.chapter_id, signal), { status: 422 })
  }
  await assert.rejects(getChapterPosition(courseId, videoId, 'x?y', signal), { status: 422 })
  await assert.rejects(listPublishedChapters(courseId, videoId, AbortSignal.abort()), { name: 'AbortError' })
  await assert.rejects(getChapterPosition(courseId, videoId, first.chapter_id, AbortSignal.abort()), { name: 'AbortError' })
  assert.equal(fetch.mock.callCount(), 0)
})

test('拒绝其他视频、未确认、无效区间、重复或乱序的目录，保留合法同起点顺序', async t => {
  const sameStart = { ...second, start_seconds: 0 }
  const fetch = t.mock.method(globalThis, 'fetch', async () => list([first, sameStart]))
  const read = () => listPublishedChapters(courseId, videoId, new AbortController().signal)
  assert.deepEqual(await read(), [first, sameStart])
  for (const response of [
    list([first], otherId), list(null), list([first, first]), list([second, first]), list([sameStart, first]),
    ...[
      { video_id: otherId }, { confirmation: 'pending' }, { chapter_id: '..' }, { sequence_no: 0 },
      { start_seconds: -1 }, { end_seconds: 0 }, { start_seconds: '0' }, { title: ' ' },
      { summary: null }, { ai_generated: 'true' },
    ].map(change => list([{ ...first, ...change }])),
  ]) {
    fetch.mock.mockImplementation(async () => response)
    await assert.rejects(read(), /章节|视频/)
  }
})

test('定位响应的 ID 必须匹配，起点缺失、非数字或为负时禁止跳转', async t => {
  const fetch = t.mock.method(globalThis, 'fetch')
  for (const payload of [
    { chapter_id: second.chapter_id }, { video_id: otherId },
    ...[undefined, null, '300', -1].map(start_seconds => ({ start_seconds })),
  ]) {
    fetch.mock.mockImplementation(async () => Response.json({ chapter_id: first.chapter_id, start_seconds: 0, ...payload }))
    await assert.rejects(getChapterPosition(courseId, videoId, first.chapter_id, new AbortController().signal),
      { status: 409, code: 'INVALID_POSITION' })
  }
})

// 用响应式属性模拟播放页，作用域停止等价于面板卸载。只有 HTTP 和播放器边界使用替身。
async function mountPanel(t, respond) {
  const fetch = t.mock.method(globalThis, 'fetch', respond)
  const openPosition = t.mock.fn(async () => {})
  const unavailable = t.mock.fn()
  const denied = t.mock.fn()
  const props = reactive({
    courseId, video: { id: videoId, title: '数值分析', durationSeconds: 700 }, currentTime: null,
    isCurrentSession: () => true, openPosition,
  })
  const scope = effectScope()
  t.after(() => scope.stop())
  const panel = scope.run(() => useChapterNavigation(props, denied, unavailable))
  await settle()
  return { ...panel, props, fetch, openPosition, unavailable, denied, scope }
}

test('当前章节按播放时间左闭右开高亮，暂停、空档及小数秒正确处理', async t => {
  const { props, activeId } = await mountPanel(t, async () => list())
  for (const [time, id] of [
    [null, undefined], [0, first.chapter_id], [299.999, first.chapter_id], [300, second.chapter_id],
    [620.499, second.chapter_id], [620.5, undefined], [700, undefined],
  ]) {
    props.currentTime = time
    assert.equal(activeId.value, id)
  }
})

test('章节时间只显示整秒，接近下一分钟或小时也不进位', () => {
  assert.deepEqual(
    [0, 0.875, 59.9999, 60, 301.5, 462.125, 3599.9999, 3600, 3661.125].map(formatChapterTime),
    ['0:00', '0:00', '0:59', '1:00', '5:01', '7:42', '59:59', '1:00:00', '1:01:01'],
  )
})

test('同一秒内修订起点，显示仍为 7:42，跳转和高亮使用最新的 462.125 秒', async t => {
  const old = { ...second, start_seconds: 462.875 }
  const revised = { ...second, start_seconds: 462.125 }
  let reads = 0
  const p = await mountPanel(t, async url =>
    url === path ? list([reads++ ? revised : old]) : position(revised))
  assert.equal(formatChapterTime(p.chapters.value[0].start_seconds), '7:42')
  await p.locate(second.chapter_id)
  assert.deepEqual(p.openPosition.mock.calls[0].arguments.slice(0, 2), [videoId, 462.125])
  assert.equal(formatChapterTime(p.chapters.value[0].start_seconds), '7:42')
  p.props.currentTime = 462.124
  assert.equal(p.activeId.value, undefined)
  p.props.currentTime = 462.125
  assert.equal(p.activeId.value, second.chapter_id)
})

test('点击旧目录以修订后的 301.5 秒定位，重读区间并按播放器实际时间高亮', async t => {
  const revised = { ...second, start_seconds: 301.5, summary: '修订后的摘要' }
  let reads = 0
  const p = await mountPanel(t, async url =>
    url === path ? list([first, reads++ ? revised : second]) : position(revised))
  p.props.currentTime = 300
  await p.locate(second.chapter_id)
  assert.deepEqual(p.openPosition.mock.calls[0].arguments.slice(0, 2), [videoId, 301.5])
  assert.deepEqual(p.chapters.value, [first, revised])
  assert.equal(p.activeId.value, undefined)
  p.props.currentTime = 301.5
  assert.equal(p.activeId.value, second.chapter_id)
})

test('读目录失败可重试，只有成功返回空数组才显示空目录', async t => {
  const p = await mountPanel(t, async () => failure(503, 'VIDEO_SERVICE_UNAVAILABLE'))
  assert.equal(p.state.value, 'failed')
  p.fetch.mock.mockImplementation(async () => list([]))
  await p.load()
  assert.equal(p.state.value, 'ready')
  assert.deepEqual(p.chapters.value, [])
  assert.equal(p.notice.value, '')
  assert.equal(p.openPosition.mock.callCount(), 0)
})

test('合集时长未知或过期时仍将服务端确认的起点交给播放器校验', async t => {
  const p = await mountPanel(t, async url => url === path ? list() : position(second))
  for (const duration of [null, 120, 300]) {
    p.props.video.durationSeconds = duration
    await p.locate(second.chapter_id)
    assert.equal(p.positionError.value, undefined)
  }
  assert.deepEqual(p.openPosition.mock.calls.map(call => call.arguments.slice(0, 2)),
    [[videoId, 300], [videoId, 300], [videoId, 300]])
})

test('最新起点超出实际媒体时长时提示时间点无效，保留当前高亮', async t => {
  const p = await mountPanel(t, async url => url === path ? list() : position(second))
  p.props.currentTime = 15
  p.openPosition.mock.mockImplementation(async () => { throw new ApiError(409, 'INVALID_POSITION') })
  await p.locate(second.chapter_id)
  assert.equal(p.openPosition.mock.callCount(), 1)
  assert.match(p.positionError.value.message, /时间点无效/)
  assert.equal(p.positionError.value.retryable, false)
  assert.equal(p.activeId.value, first.chapter_id)
})

test('定位接口返回 409 或 422 保持原位，503 可重试至第 0 秒', async t => {
  const p = await mountPanel(t, async () => list())
  p.props.currentTime = 310
  for (const [response, message] of [
    [failure(409, 'INVALID_POSITION'), '时间点无效'],
    [failure(422, 'INVALID_REQUEST'), '定位参数有误'],
    [failure(503, 'VIDEO_SERVICE_UNAVAILABLE'), '视频暂不可用'],
  ]) {
    p.fetch.mock.mockImplementation(async () => response)
    await p.locate(first.chapter_id)
    assert.ok(p.positionError.value.message.includes(message))
    assert.equal(p.activeId.value, second.chapter_id)
  }
  assert.equal(p.positionError.value.retryable, true)
  assert.equal(p.openPosition.mock.callCount(), 0)
  p.fetch.mock.mockImplementation(async () => position(first))
  await p.locate(first.chapter_id)
  assert.equal(p.openPosition.mock.calls[0].arguments[1], 0)
  assert.equal(p.positionError.value, undefined)
})

test('章节失效只刷新目录，视频下架则清空目录并通知播放页刷新合集', async t => {
  let reads = 0
  const p = await mountPanel(t, async url => {
    if (url === path) return reads++ ? list([second]) : list()
    return failure(404, url.includes(first.chapter_id) ? 'TARGET_NOT_FOUND' : 'VIDEO_NOT_FOUND')
  })
  await p.locate(first.chapter_id)
  assert.deepEqual(p.chapters.value, [second])
  assert.match(p.notice.value, /已刷新/)
  assert.equal(p.unavailable.mock.callCount(), 0)
  await p.locate(second.chapter_id)
  assert.equal(p.state.value, 'unavailable')
  assert.deepEqual(p.chapters.value, [])
  assert.deepEqual(p.unavailable.mock.calls[0].arguments, [videoId])
  assert.equal(p.openPosition.mock.callCount(), 0)
})

test('目录请求遇到 401、定位遇到 403、播放器拒绝时均清空受限内容', async t => {
  const p = await mountPanel(t, async () => failure(401, 'AUTH_REQUIRED'))
  assert.equal(p.state.value, 'denied')
  p.fetch.mock.mockImplementation(async url => url === path ? list() : failure(403, 'FORBIDDEN'))
  await p.load()
  await p.locate(first.chapter_id)
  assert.deepEqual(p.chapters.value, [])
  assert.equal(p.openPosition.mock.callCount(), 0)
  await p.load()
  p.fetch.mock.mockImplementation(async () => position(first))
  p.openPosition.mock.mockImplementation(async () => { throw new ApiError(401) })
  await p.locate(first.chapter_id)
  assert.deepEqual(p.chapters.value, [])
  assert.equal(p.state.value, 'denied')
  assert.deepEqual(p.denied.mock.calls.map(call => call.arguments[0]), [401, 403, 401])
})

test('后点的章节优先，旧定位迟到或等待媒体时切换视频均不会覆盖新选择', async t => {
  const pending = Promise.withResolvers()
  const p = await mountPanel(t, async url => {
    if (url.endsWith('/chapters')) return url === path ? list() : list([], otherId)
    return url.includes(first.chapter_id) ? pending.promise : position(second)
  })
  const old = p.locate(first.chapter_id)
  await p.locate(second.chapter_id)
  pending.resolve(position(first))
  await old
  assert.equal(p.openPosition.mock.callCount(), 1)
  assert.equal(p.openPosition.mock.calls[0].arguments[1], 300)
  assert.equal(p.fetch.mock.calls[1].arguments[1].signal.aborted, true)
  const media = Promise.withResolvers()
  p.openPosition.mock.mockImplementation(() => media.promise)
  const jump = p.locate(second.chapter_id)
  await settle()
  const signal = p.openPosition.mock.calls[1].arguments[2]
  p.props.video.id = otherId
  await settle()
  assert.equal(signal.aborted, true)
  media.reject(new ApiError(404, 'VIDEO_NOT_FOUND'))
  await jump
  assert.equal(p.unavailable.mock.callCount(), 0)
  assert.deepEqual(p.chapters.value, [])
  assert.equal(p.state.value, 'ready')
})

test('切换课程和卸载面板丢弃旧响应，即使请求未响应取消也不会跳转', async t => {
  const old = Promise.withResolvers()
  const positionRequest = Promise.withResolvers()
  const p = await mountPanel(t, async url => {
    if (url === path) return old.promise
    return url.endsWith('/chapters') ? list([second]) : positionRequest.promise
  })
  assert.equal(p.state.value, 'loading')
  p.props.courseId = otherId
  await settle()
  old.resolve(list([first]))
  await settle()
  assert.deepEqual(p.chapters.value, [second])
  const jump = p.locate(second.chapter_id)
  p.scope.stop()
  positionRequest.resolve(position(second))
  await jump
  assert.equal(p.openPosition.mock.callCount(), 0)
})

test('等待定位期间会话被替换时，丢弃成功响应并通知播放页', async t => {
  const pending = Promise.withResolvers()
  const p = await mountPanel(t, async url => url === path ? list() : pending.promise)
  const jump = p.locate(first.chapter_id)
  p.props.isCurrentSession = () => false
  pending.resolve(position(first))
  await jump
  assert.equal(p.openPosition.mock.callCount(), 0)
  assert.deepEqual(p.chapters.value, [])
  assert.equal(p.denied.mock.calls[0].arguments[0], 401)
})

test('加载目录发现视频下架时仅通知课程页一次，不重复请求失效目录', async t => {
  const p = await mountPanel(t, async () => failure(404, 'VIDEO_NOT_FOUND'))
  assert.equal(p.state.value, 'unavailable')
  assert.deepEqual(p.chapters.value, [])
  assert.equal(p.unavailable.mock.callCount(), 1)
  assert.deepEqual(p.unavailable.mock.calls[0].arguments, [videoId])
  assert.equal(p.fetch.mock.callCount(), 1)
})

test('重叠区间只高亮最近起点，播放进度更新不触发新请求', async t => {
  const p = await mountPanel(t, async () => list([first, { ...second, start_seconds: 120, end_seconds: 180 }]))
  p.props.currentTime = 120
  assert.equal(p.activeId.value, second.chapter_id)
  p.props.currentTime = 180
  assert.equal(p.activeId.value, first.chapter_id)
  await settle()
  assert.equal(p.fetch.mock.callCount(), 1)
})

test('locate 同步触发 onLocateStart，cancelLocate 仅中止在途定位而不中止目录加载', async t => {
  const events = []
  const posGate = Promise.withResolvers()
  const loadGate = Promise.withResolvers()
  let loadCalls = 0
  const p = await mountPanel(t, async url => {
    if (url === path) return loadCalls++ === 0 ? list() : loadGate.promise
    return posGate.promise
  })
  p.props.onLocateStart = () => events.push('start')
  const locatePromise = p.locate(first.chapter_id)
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
  assert.deepEqual(p.chapters.value, [second])
})
