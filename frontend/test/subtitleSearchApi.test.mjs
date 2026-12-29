import assert from 'node:assert/strict'
import test from 'node:test'

import { ApiError } from '../src/api.ts'
import { getSubtitleContext, getSubtitlePosition, searchSubtitles } from '../src/subtitleSearchApi.ts'

const id = n => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const course = id(1)
const video = id(2)
const segment = id(3)
const base = `/api/courses/${course}`
const target = `${base}/videos/${video}/subtitle-segments/${segment}`
const signal = new AbortController().signal
const hit = { video_id: video, video_title: '第一讲', segment_id: segment, text: '偏微分方程', start_seconds: 118 }
const page = { items: [hit], page: 1, page_size: 20, total: 1 }
const before = { segment_id: id(4), text: '上一句', start_seconds: 116, end_seconds: 118 }
const current = { segment_id: segment, text: hit.text, start_seconds: 118, end_seconds: 120 }
const after = { segment_id: id(5), text: '下一句', start_seconds: 120, end_seconds: 122 }
const context = { video_id: video, hit_segment_id: segment, items: [before, current, after] }
const search = () => searchSubtitles(course, '方程', 1, signal)
const expand = () => getSubtitleContext(course, video, segment, signal)
const locate = () => getSubtitlePosition(course, video, segment, signal)

test('#28 课程检索编码字面关键词，使用固定页长和请求信号，不缓存学生数据', async t => {
  const keyword = '偏微分 %_\\&+#?='
  const expected = { ...page, page: 2, total: 21 }
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    const params = new URLSearchParams({ keyword, page: '2', page_size: '20' })
    assert.equal(url, `${base}/subtitle-search?${params}`)
    assert.deepEqual(options, { cache: 'no-store', signal })
    return Response.json(expected)
  })
  assert.deepEqual(await searchSubtitles(course, `  ${keyword}　`, 2, signal), expected)
})

test('#28 空白、NUL、非法页码和非法路径参数均在发送前拒绝', async t => {
  const network = t.mock.method(globalThis, 'fetch', async () => Response.json({}))
  for (const word of ['', ' \t\n\u3000\u00a0', '关\0键']) {
    await assert.rejects(searchSubtitles(course, word, 1, signal), { status: 422 })
  }
  for (const number of [0, -1, 1.5, Infinity, 2 ** 53]) {
    await assert.rejects(searchSubtitles(course, '方程', number, signal), { status: 422 })
  }
  await assert.rejects(searchSubtitles('../other', '方程', 1, signal), { status: 422 })
  for (const call of [getSubtitleContext, getSubtitlePosition]) {
    for (const args of [['..', video, segment], [course, '../v', segment], [course, video, 'x?y']]) {
      await assert.rejects(call(...args, signal), { status: 422 })
    }
  }
  assert.equal(network.mock.callCount(), 0)
})

test('#29 两个视频同秒命中保留各自关联，空结果不补数据', async t => {
  const other = { ...hit, video_id: id(6), segment_id: id(7), video_title: '第二讲', text: '<img onerror=x>方程' }
  const result = { ...page, items: [hit, other], total: 2 }
  const network = t.mock.method(globalThis, 'fetch', async () => Response.json(result))
  assert.deepEqual(await search(), result)
  const empty = { ...page, items: [], total: 0 }
  network.mock.mockImplementation(async () => Response.json(empty))
  assert.deepEqual(await search(), empty)
})

test('#29 拒绝不一致的分页、重复片段、缺失字段和无效时间', async t => {
  const network = t.mock.method(globalThis, 'fetch', async () => Response.json({}))
  for (const invalid of [
    null, {}, { ...page, page: 2 }, { ...page, page_size: 15 }, { ...page, items: null },
    ...[-1, 1.5, '1', 0, 2, 2 ** 53].map(total => ({ ...page, total })),
    { ...page, total: 2, items: [hit, hit] },
    ...[null, { ...hit, video_id: '' }, { ...hit, video_title: ' ' }, { ...hit, segment_id: 'bad' },
      { ...hit, text: null }, { ...hit, start_seconds: -1 }, { ...hit, start_seconds: '118' }]
      .map(item => ({ ...page, items: [item] })),
  ]) {
    network.mock.mockImplementation(async () => Response.json(invalid))
    await assert.rejects(search(), /字幕检索/)
  }
})

test('#30 逐次获取同视频上下文，允许首、末、单条和相同起点', async t => {
  const network = t.mock.method(globalThis, 'fetch', async () => Response.json({}))
  for (const items of [
    context.items, [before, current], [current, after], [current],
    [{ ...before, start_seconds: 118, end_seconds: 120 }, current, after],
  ]) {
    network.mock.mockImplementation(async (url, options) => {
      assert.equal(url, `${target}/context`)
      assert.deepEqual(options, { cache: 'no-store', signal })
      return Response.json({ ...context, items })
    })
    assert.deepEqual(await expand(), items)
  }
})

test('#30 不接受跨视频或错配的命中、缺项、重复、倒序、无效区间与单侧多条', async t => {
  const network = t.mock.method(globalThis, 'fetch', async () => Response.json({}))
  const early = { ...before, segment_id: id(8), start_seconds: 100 }
  const late = { ...after, segment_id: id(9), start_seconds: 125, end_seconds: 126 }
  for (const data of [
    null, { ...context, video_id: id(8) }, { ...context, hit_segment_id: id(8) },
    ...[[], null, [before], [current, current], [current, after, late], [early, before, current],
      [early, before, current, after], [after, current], [current, before], [null, current],
      [{ ...before, segment_id: 'bad' }, current], [{ ...before, video_id: id(9) }, current], [{ ...current, text: '　' }],
      [{ ...current, start_seconds: -1 }], [{ ...current, end_seconds: 118 }]]
      .map(items => ({ ...context, items })),
  ]) {
    network.mock.mockImplementation(async () => Response.json(data))
    await assert.rejects(expand(), /上下文/)
  }
})

test('#31 定位只用稳定 ID，重新查询最新起点，保留零秒和小数精度', async t => {
  const network = t.mock.method(globalThis, 'fetch', async () => Response.json({}))
  for (const start_seconds of [118, 121.25, 0]) {
    network.mock.mockImplementation(async (url, options) => {
      assert.equal(url, `${target}/position`)
      assert.deepEqual(options, { cache: 'no-store', signal })
      return Response.json({ segment_id: segment, start_seconds })
    })
    assert.equal(await locate(), start_seconds)
  }
})

test('#31 错片段或无效起点按 INVALID_POSITION 处理，不用旧时间或零秒兜底', async t => {
  const network = t.mock.method(globalThis, 'fetch', async () => Response.json({}))
  for (const data of [
    null, {}, { segment_id: id(7), start_seconds: 118 }, { segment_id: segment, video_id: id(8), start_seconds: 118 },
    ...[-1, null, '121', false].map(start_seconds => ({ segment_id: segment, start_seconds })),
  ]) {
    network.mock.mockImplementation(async () => Response.json(data))
    await assert.rejects(locate(), { status: 409, code: 'INVALID_POSITION' })
  }
  network.mock.mockImplementation(async () => new Response(`{"segment_id":"${segment}","start_seconds":1e1000}`))
  await assert.rejects(locate(), { status: 409, code: 'INVALID_POSITION' })
})

test('#27 原样传递登录失效、撤权、撤回发布、时间无效及服务失败，不能当成空结果', async t => {
  const network = t.mock.method(globalThis, 'fetch', async () => Response.json({}))
  for (const [status, code] of [
    [401, 'AUTH_REQUIRED'], [403, 'FORBIDDEN'], [404, 'TARGET_NOT_FOUND'],
    [409, 'INVALID_POSITION'], [422, 'INVALID_REQUEST'], [503, 'COURSE_UNAVAILABLE'],
  ]) {
    network.mock.mockImplementation(async () => Response.json({ detail: { code } }, { status }))
    for (const read of [search, expand, locate]) {
      await assert.rejects(read(), e => e instanceof ApiError && e.status === status && e.code === code)
    }
  }
})

test('已取消的搜索不发请求，网络层忽略取消时也丢弃迟到结果', async t => {
  const controller = new AbortController()
  const network = t.mock.method(globalThis, 'fetch', async () => {
    controller.abort()
    return Response.json(page)
  })
  const run = () => searchSubtitles(course, '方程', 1, controller.signal)
  await assert.rejects(run(), { name: 'AbortError' })
  await assert.rejects(run(), { name: 'AbortError' })
  assert.equal(network.mock.callCount(), 1)
})
