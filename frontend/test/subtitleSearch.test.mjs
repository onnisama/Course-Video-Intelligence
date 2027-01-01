import assert from 'node:assert/strict'
import test from 'node:test'
import { nextTick, ref } from 'vue'

import { ApiError } from '../src/api.ts'
import { useStudentCoursePlayer } from '../src/studentPlayer.ts'
import { formatHitTime, splitMatch, useSubtitleSearch } from '../src/useSubtitleSearch.ts'

const id = n => '00000000-0000-4000-8000-' + String(n).padStart(12, '0')
const courseId = id(1)
const video = id(2)
const first = { video_id: video, video_title: '例题', segment_id: id(3), text: '边界条件', start_seconds: 118 }
const second = { ...first, segment_id: id(4), text: '初始条件', start_seconds: 121 }
const page = (items = [first, second]) => ({ items, total: items.length, page: 1, page_size: 20 })
const context = hit => ({
  video_id: video, hit_segment_id: hit.segment_id,
  items: [{ ...hit, end_seconds: hit.start_seconds + 1 }],
})
const position = (hit, seconds) => ({ segment_id: hit.segment_id, start_seconds: seconds })
const http = (status, code) => Response.json({ detail: { code } }, { status })

function setup(t, options = {}) {
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json(page()))
  const denied = t.mock.fn()
  const open = t.mock.fn()
  const refresh = t.mock.fn()
  const state = useSubtitleSearch({
    courseId, hasVideo: () => true, isCurrentSession: () => true,
    onDenied: denied, openPosition: open, refreshVideos: refresh, ...options,
  })
  state.input.value = '条件'
  t.after(state.reset)
  return { ...state, fetch, denied, open, refresh }
}

test('关键词只作字面匹配，保留大小写和输入原文，重复命中与整秒、毫秒分别展示', () => {
  assert.deepEqual(splitMatch('Ai + AI', 'ai'), ['', 'Ai', ' + ', 'AI', ''])
  assert.deepEqual(splitMatch('A%_\\[.*B', '%_\\[.*'), ['A', '%_\\[.*', 'B'])
  assert.deepEqual(splitMatch('<script>', ''), ['<script>'])
  assert.equal(formatHitTime(118), '1:58')
  assert.equal(formatHitTime(1.001), '0:01.001')
  assert.equal(formatHitTime(1.002), '0:01.002')
  assert.equal(formatHitTime(3599.9999), '1:00:00')
})

test('只含空白不请求；422 和 503 区别于零命中，重试仍可恢复', async t => {
  const s = setup(t)
  s.input.value = '\u3000 \t\u00a0'
  await s.search()
  assert.equal(s.error.value, '请输入关键词')
  assert.equal(s.fetch.mock.callCount(), 0)
  s.input.value = '边界'
  for (const status of [422, 503]) {
    s.fetch.mock.mockImplementation(async () => http(status))
    await s.search()
    assert.equal(s.result.value, undefined)
    assert.match(s.error.value, status === 422 ? /参数/ : /暂不可用/)
  }
  s.fetch.mock.mockImplementation(async () => Response.json(page([])))
  await s.search()
  assert.equal(s.result.value.total, 0)
  assert.equal(s.error.value, '')
})

test('先发的查询晚到，即使失败或返回 403 也不能覆盖新关键词或清除新会话', async t => {
  const s = setup(t)
  for (const late of [Response.json(page()), http(403)]) {
    const gate = Promise.withResolvers()
    s.fetch.mock.mockImplementationOnce(() => gate.promise)
    const old = s.search()
    s.input.value += '新'
    s.fetch.mock.mockImplementation(async () => Response.json(page([second])))
    await s.search()
    gate.resolve(late)
    await old
    assert.deepEqual(s.result.value, page([second]))
    assert.equal(s.loading.value, false)
    assert.equal(s.denied.mock.callCount(), 0)
  }
})

test('翻页时命中数缩减导致空页，回到有效页重新获取', async t => {
  const s = setup(t)
  s.fetch.mock.mockImplementationOnce(async () => Response.json({ ...page(), page: 2, items: [] }))
  await s.search(2)
  assert.equal(s.result.value.page, 1)
  assert.equal(s.fetch.mock.callCount(), 2)
})

test('视频不在当前合集时先刷新，仍然不可见则隐藏整页及计数', async t => {
  let visible = false
  const s = setup(t, { hasVideo: () => visible })
  await s.search()
  assert.equal(s.refresh.mock.callCount(), 1)
  assert.equal(s.result.value, undefined)
  assert.match(s.error.value, /暂不可用/)
  visible = true
  await s.search()
  assert.equal(s.result.value.total, 2)
})

test('折叠、切换目标、退出搜索均使未完成的上下文请求失效', async t => {
  const s = setup(t)
  for (const action of [() => s.toggleContext(first), () => s.toggleContext(second), s.reset]) {
    const gate = Promise.withResolvers()
    s.fetch.mock.mockImplementationOnce(() => gate.promise)
    const pending = s.toggleContext(first)
    const signal = s.fetch.mock.calls.at(-1).arguments[1].signal
    s.fetch.mock.mockImplementation(async () => Response.json(context(second)))
    await action()
    assert.equal(signal.aborted, true)
    gate.resolve(Response.json(context(first)))
    await pending
    assert.notEqual(s.context.value?.id, first.segment_id)
  }
})

test('上下文 503 可以原地重试，定位与上下文 404 都会清除旧命中并刷新合集', async t => {
  const s = setup(t)
  await s.search()
  s.fetch.mock.mockImplementationOnce(async () => http(503))
  await s.toggleContext(first)
  assert.match(s.context.value.error, /暂不可用/)
  s.fetch.mock.mockImplementationOnce(async () => Response.json(context(first)))
  await s.toggleContext(first)
  assert.equal(s.context.value.items[0].text, first.text)
  s.fetch.mock.mockImplementation(async () => http(404))
  await s.toggleContext(second)
  assert.equal(s.result.value, undefined)
  assert.equal(s.context.value, undefined)
  await s.locate(first)
  assert.equal(s.open.mock.callCount(), 0)
  assert.equal(s.refresh.mock.callCount(), 2)
})

async function startConcurrentRequests(s, targetVideo = id(5)) {
  s.fetch.mock.mockImplementationOnce(async () => Response.json(page([first, { ...second, video_id: targetVideo }])))
  await s.search()
  const [a, b] = s.result.value.items
  const expansion = Promise.withResolvers()
  const jump = Promise.withResolvers()
  s.fetch.mock.mockImplementationOnce(() => expansion.promise)
  const expanding = s.toggleContext(a)
  s.fetch.mock.mockImplementationOnce(() => jump.promise)
  const locating = s.locate(b)
  return { expansion, expanding, jump, locating, b }
}

test('视频 A 的上下文迟到并返回 404，清除旧命中并刷新合集，视频 B 仍按最新起点跳转', async t => {
  const s = setup(t)
  const { expansion, expanding, jump, locating, b } = await startConcurrentRequests(s)
  expansion.resolve(http(404, 'VIDEO_NOT_FOUND'))
  await expanding
  assert.equal(s.context.value, undefined)
  assert.equal(s.result.value, undefined)
  assert.deepEqual(s.refresh.mock.calls[0].arguments, [video])
  jump.resolve(Response.json(position(b, 8.125)))
  await locating
  assert.equal(s.open.mock.callCount(), 1)
  assert.deepEqual(s.open.mock.calls[0].arguments.slice(0, 2), [b.video_id, 8.125])
  assert.equal(s.locating.value, '')
})

test('同视频的另一片段正在定位时，仅视频下架会取消跳转，单条字幕失效不影响它', async t => {
  const s = setup(t)
  for (const code of ['VIDEO_NOT_FOUND', 'TARGET_NOT_FOUND']) {
    s.open.mock.resetCalls()
    const { expansion, expanding, jump, locating, b } = await startConcurrentRequests(s, video)
    expansion.resolve(http(404, code))
    await expanding
    assert.equal(s.result.value, undefined)
    jump.resolve(Response.json(position(b, 8.125)))
    await locating
    assert.equal(s.open.mock.callCount(), code === 'VIDEO_NOT_FOUND' ? 0 : 1)
    assert.equal(s.locating.value, '')
  }
})

test('并发请求中上下文返回 401 或 403，清空命中并阻止另一视频跳转', async t => {
  const s = setup(t)
  for (const status of [401, 403]) {
    const { expansion, expanding, jump, locating, b } = await startConcurrentRequests(s)
    expansion.resolve(http(status))
    await expanding
    assert.equal(s.denied.mock.calls.at(-1).arguments[0], status)
    assert.equal(s.context.value, undefined)
    assert.equal(s.result.value, undefined)
    jump.resolve(Response.json(position(b, 8.125)))
    await locating
    assert.equal(s.open.mock.callCount(), 0)
    assert.equal(s.locating.value, '')
  }
})

test('只按最后一次点击的目标定位，重发后的最新起点替换旧值', async t => {
  const s = setup(t)
  await s.search()
  const [a, b] = s.result.value.items
  const gate = Promise.withResolvers()
  s.fetch.mock.mockImplementationOnce(() => gate.promise)
  const old = s.locate(b)
  s.fetch.mock.mockImplementationOnce(async () => Response.json(position(a, 121)))
  await s.locate(a)
  gate.resolve(Response.json(position(b, 123)))
  await old
  assert.equal(s.open.mock.callCount(), 1)
  assert.deepEqual(s.open.mock.calls[0].arguments.slice(0, 2), [video, 121])
  assert.equal(a.start_seconds, 121)
  assert.equal(b.start_seconds, 121)
  assert.equal(s.locating.value, '')
})

test('无效起点、参数错误和服务故障不尝试用旧值跳转', async t => {
  const s = setup(t)
  for (const [status, hint] of [[409, /时间点无效/], [422, /定位参数/], [503, /暂不可用/]]) {
    s.fetch.mock.mockImplementation(async () => http(status))
    await s.locate(first)
    assert.match(s.positionError.value.message, hint)
  }
  assert.equal(s.open.mock.callCount(), 0)
})

test('任意阶段的权限拒绝清空已读内容并通知播放器', async t => {
  const s = setup(t)
  for (const [fn, status] of [[s.search, 401], [s.toggleContext, 403], [s.locate, 403]]) {
    await s.search()
    s.fetch.mock.mockImplementationOnce(async () => http(status))
    await fn(fn === s.search ? 1 : first)
    assert.equal(s.result.value, undefined)
    assert.equal(s.context.value, undefined)
    assert.equal(s.denied.mock.calls.at(-1).arguments[0], status)
  }
  assert.equal(s.denied.mock.callCount(), 3)
})

test('跨标签换号和播放器验权失败时，在途定位不保留旧数据', async t => {
  let valid = true
  const s = setup(t, {
    isCurrentSession: () => valid,
    openPosition: async () => { throw new ApiError(403) },
  })
  await s.search()
  s.fetch.mock.mockImplementation(async () => Response.json(position(first, 121)))
  await s.locate(first)
  assert.equal(s.result.value, undefined)
  assert.equal(s.denied.mock.calls[0].arguments[0], 403)
  const pending = s.locate(first)
  valid = false
  await pending
  assert.equal(s.denied.mock.calls.at(-1).arguments[0], 401)
})

test('片单独立复核移除视频时，清空搜索和上下文，不保留旧总数', async t => {
  const visible = ref(true)
  const s = setup(t, { hasVideo: () => visible.value })
  await s.search()
  s.fetch.mock.mockImplementationOnce(async () => Response.json(context(first)))
  await s.toggleContext(s.result.value.items[0])
  visible.value = false
  await nextTick()
  assert.equal(s.result.value, undefined)
  assert.equal(s.context.value, undefined)
  assert.match(s.error.value, /暂不可用/)
})

test('撤回视频即使刷新合集失败也不展示旧结果，传入目标视频 ID 供播放器立即移除', async t => {
  const refresh = t.mock.fn(async () => { throw new ApiError(503) })
  const s = setup(t, { refreshVideos: refresh })
  await s.search()
  s.fetch.mock.mockImplementationOnce(async () => http(404, 'VIDEO_NOT_FOUND'))
  await s.locate(s.result.value.items[0])
  assert.deepEqual(refresh.mock.calls[0].arguments, [video])
  assert.equal(s.result.value, undefined)
  assert.match(s.error.value, /课程视频暂不可用/)
})

test('展开时同步已修订的原文和时间，旧上下文返回晚于点击定位时不回退', async t => {
  const s = setup(t)
  await s.search()
  const hit = s.result.value.items[0]
  s.fetch.mock.mockImplementationOnce(async () => Response.json(context({
    ...hit, start_seconds: 119, text: '修订后的条件',
  })))
  await s.toggleContext(hit)
  assert.equal(hit.text, '修订后的条件')
  assert.equal(hit.start_seconds, 119)
  await s.toggleContext(hit)
  const old = Promise.withResolvers()
  s.fetch.mock.mockImplementationOnce(() => old.promise)
  const pending = s.toggleContext(hit)
  s.fetch.mock.mockImplementationOnce(async () => Response.json(position(hit, 121)))
  await s.locate(hit)
  old.resolve(Response.json(context(first)))
  await pending
  assert.equal(s.context.value, undefined)
  assert.equal(hit.start_seconds, 121)
  assert.equal(hit.text, '修订后的条件')
})

test('更新合集保留仍可见的选片，下架移除当前播放，撤权清空课程', async () => {
  const player = useStudentCoursePlayer({
    getCourseDetail: async () => ({ id: courseId, role: 'student' }),
    listPublishedVideos: async () => [{ id: video }],
  })
  await player.loadCourse(courseId)
  player.selectVideo(video)
  player.updatePublished([{ id: video }, { id: id(5) }])
  assert.equal(player.selectedVideoId.value, video)
  player.updatePublished([{ id: id(5) }])
  assert.equal(player.selectedVideoId.value, null)
  player.denyAccess()
  assert.equal(player.view.value.kind, 'unavailable')
  assert.deepEqual(player.videos.value, [])
})

test('locate 返回结果状态，cancelLocate 立即中止在途定位并阻止覆盖新选择', async t => {
  const s = setup(t)
  await s.search()
  const hit = s.result.value.items[0]

  // 成功
  s.fetch.mock.mockImplementationOnce(async () => Response.json(position(hit, 42)))
  assert.deepEqual(await s.locate(hit), { ok: true })

  // 409 失败
  s.fetch.mock.mockImplementationOnce(async () => http(409))
  const conflict = await s.locate(hit)
  assert.equal(conflict.ok, false)
  assert.match(conflict.message, /时间点无效/)

  // 404 失败
  s.fetch.mock.mockImplementationOnce(async () => http(404, 'VIDEO_NOT_FOUND'))
  const missing = await s.locate(hit)
  assert.equal(missing.ok, false)
  assert.match(missing.message, /暂不可用/)

  // cancelLocate 取消在途定位
  s.open.mock.resetCalls()
  const gate = Promise.withResolvers()
  s.fetch.mock.mockImplementationOnce(() => gate.promise)
  const pending = s.locate(hit)
  const signal = s.fetch.mock.calls.at(-1).arguments[1].signal
  s.cancelLocate()
  assert.equal(signal.aborted, true)
  gate.resolve(Response.json(position(hit, 99)))
  assert.deepEqual(await pending, { ok: false, cancelled: true })
  assert.equal(s.open.mock.callCount(), 0)
  assert.equal(s.locating.value, '')
})

test('locate 同步触发 onLocateStart 以便协调器立即取消其他定位通道', async t => {
  const events = []
  const s = setup(t, { onLocateStart: () => events.push('start') })
  await s.search()
  const hit = s.result.value.items[0]
  const gate = Promise.withResolvers()
  s.fetch.mock.mockImplementationOnce(() => gate.promise)
  const pending = s.locate(hit)
  events.push('after-call')
  assert.deepEqual(events, ['start', 'after-call'])
  gate.resolve(Response.json(position(hit, 50)))
  assert.deepEqual(await pending, { ok: true })
})
