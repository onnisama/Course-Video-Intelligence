import assert from 'node:assert/strict'
import test from 'node:test'
import { useReview } from '../src/useReview.ts'
import { ApiError, videoTransport } from '../src/api.ts'
import { acceptsAttempt, canStart, generationApi, permitsGeneration } from '../src/generation.ts'
import { canSeek, changes, draftOf, indexTimeline, shortcutAllowed, reviewBadges, timecode, validateDraft } from '../src/review.ts'
import { chronological, loadManuscript, reviewApi } from '../src/reviewApi.ts'

const video = { courseId: '11111111-1111-4111-8111-111111111111', id: '22222222-2222-4222-8222-222222222222' }
const first = { segment_id: '55555555-5555-4555-8555-555555555555', sequence_no: 1, version: 1,
  text: '今天介绍软件测试的目的。', confirmation: 'pending', start_seconds: 0, end_seconds: 5 }
const second = { ...first, segment_id: '66666666-6666-4666-8666-666666666666', sequence_no: 2,
  text: '我们用一个例子说明边界值测试。', start_seconds: 5, end_seconds: 12 }
const signal = new AbortController().signal

test('生成只能使用未过期的完整授权，未生成或明确失败时允许提交', () => {
  const scope = { services: ['asr', 'llm'], data_categories: ['audio', 'subtitle_text'],
    recipients: { asr: 'bailian', llm: 'tongji' },
    purpose: 'subtitle_and_chapter_generation', valid_until: null, revoked_at: null }
  assert.ok(permitsGeneration(scope, 0))
  for (const change of [{ services: ['asr'] }, { data_categories: ['audio'] }, { revoked_at: 'revoked' },
    { recipients: null }, { recipients: {} }, { recipients: { asr: 'bailian' } },
    { recipients: { asr: 'bailian', llm: 'other' } },
    { purpose: 'subtitle_generation' }, { valid_until: '1970-01-01T00:00:00Z' }]) {
    assert.equal(permitsGeneration({ ...scope, ...change }, 0), false)
  }
  assert.equal(permitsGeneration(null, 0), false)
  assert.equal(canStart(null), false)
  assert.ok(canStart({ generation: null, video_status: 'draft' }))
  assert.ok(canStart({ generation: { progress: 'failed' }, video_status: 'draft' }))
  assert.equal(canStart({ generation: { progress: 'processing' }, video_status: 'draft' }), false)
  assert.equal(canStart({ generation: null, video_status: 'published' }), false)
})

test('迟到的旧尝试或同一次的旧进度都不能覆盖新结果', () => {
  const attempt = { attempt_no: 2, task_id: 'new', progress: 'succeeded' }
  for (const stale of [null, { ...attempt, attempt_no: 1 }, { ...attempt, task_id: 'old' },
    { ...attempt, progress: 'processing' }]) assert.equal(acceptsAttempt(attempt, stale), false)
  assert.ok(acceptsAttempt({ ...attempt, progress: 'processing' }, attempt))
})

test('12 秒样例的时间轴左闭右开，重叠全标，空档清空', () => {
  const active = indexTimeline(chronological([second, first]))
  assert.deepEqual(active(4.99), [0])
  assert.deepEqual(active(5), [1])
  assert.deepEqual(active(12), [])
  const intervals = indexTimeline([first, { ...second, start_seconds: 3 }, { start_seconds: 4, end_seconds: 6 }])
  assert.deepEqual(intervals(4), [0, 1, 2])
  assert.deepEqual(intervals(6), [1])
  assert.ok(canSeek(5, 12))
  for (const invalid of [12, -1, NaN, Infinity]) assert.equal(canSeek(invalid, 12), false)
  assert.equal(timecode(3600.1), '01:00:00.1')
  assert.equal(timecode(123.5), '02:03.5')
})

test('编辑副本与原文隔离，按实际改变的字段及原版本保存，修订与确认独立', () => {
  const d = draftOf(first)
  assert.equal(changes(first, d, false), null)
  d.text = '  软件测试的目的。 '
  assert.deepEqual(changes(first, d, false), { expected_version: 1, text: '软件测试的目的。' })
  d.start = '1.5'
  assert.deepEqual(changes(first, d, true), { expected_version: 1, text: '软件测试的目的。',
    start_seconds: 1.5, end_seconds: 5, acknowledge_access_suspension: true })
  assert.equal(first.start_seconds, 0)
  assert.deepEqual(reviewBadges(first).map(b => b.label), ['AI 生成', '待审核'])
  assert.deepEqual(reviewBadges({ ...second, version: 2, confirmation: 'confirmed' }).map(b => b.label),
    ['AI 生成', '人工已修订', '✓ 已确认'])
  assert.deepEqual(reviewBadges({ ...first, version: 2 }).map(b => b.status), ['generated', 'revised', 'pending'])
})

test('字幕与章节输入校验覆盖空白、数值和实际时长', () => {
  for (const change of [{ text: '　 ' }, { text: '空\0字节' }, { start: '' }, { end: 'NaN' },
    { start: '-1' }, { start: '6' }, { start: '5' }, { end: 'Infinity' }])
    assert.ok(validateDraft(first, { ...draftOf(first), ...change }, 12))
  assert.match(validateDraft(first, { ...draftOf(first), end: '12.1' }, 12), /12 秒/)
  const chapter = { chapter_id: 'c', title: '标题', summary: '摘要', start_seconds: 0, end_seconds: 12, version: 3 }
  const input = { ...draftOf(chapter), summary: '新摘要' }
  assert.equal(validateDraft(chapter, input, 12), '')
  assert.deepEqual(changes(chapter, input, false), { expected_version: 3, summary: '新摘要' })
  assert.ok(validateDraft(chapter, { ...input, title: '字'.repeat(201) }, 12))
  assert.ok(validateDraft(chapter, { ...input, summary: '字'.repeat(2001) }, 12))
})

test('空格快捷键让出输入框、按钮与中文输入法', () => {
  const event = { code: 'Space', target: { closest: () => null } }
  assert.ok(shortcutAllowed(event))
  assert.equal(shortcutAllowed({ ...event, target: { closest: () => ({}) } }), false)
  assert.equal(shortcutAllowed({ ...event, isComposing: true }), false)
  assert.equal(shortcutAllowed({ ...event, repeat: true }), false)
})

test('字幕和章节独立翻页，内容版本改变后丢弃混合快照', async () => {
  const history = []
  const read = async (s, c) => {
    history.push([s, c])
    return {
      video: { video_id: video.id, duration_seconds: 12, video_status: 'pending_review', content_version: history.length === 1 ? 1 : 2 },
      subtitle_segments: { items: s === 1 ? [second] : [first], page: s, page_size: 1, total: 2 },
      chapters: { items: [], page: c, page_size: 1, total: 0 },
    }
  }
  const book = await loadManuscript(read, video.id, signal)
  assert.deepEqual(history, [[1, 1], [2, 1], [1, 1], [2, 1]])
  assert.deepEqual(book.subtitles, [first, second])
  await assert.rejects(loadManuscript(read, 'wrong-video', signal))
  await assert.rejects(loadManuscript(read, video.id, AbortSignal.abort()))
})

test('实际适配器按视频归属发送请求，启动、重试、提交和发布均无请求体', async t => {
  const calls = []
  t.mock.method(globalThis, 'fetch', async (path, init) => {
    calls.push([path, init.method, init.body])
    assert.equal(init.signal, signal)
    return Response.json({})
  })
  const client = videoTransport(video)
  const api = reviewApi(client, video.id)
  const tasks = generationApi(client)
  const base = `/api/courses/${video.courseId}/videos/${video.id}/`
  assert.equal(api.preview, base + 'preview')
  await tasks.read(signal)
  await tasks.start(false, signal)
  await tasks.start(true, signal)
  const edit = { expected_version: 1, text: '校对' }
  await api.subtitle(first.segment_id, edit, signal)
  const confirm = { target_type: 'subtitle_segment', targets: [{ id: first.segment_id, expected_version: 2 }] }
  await api.confirm(confirm, signal)
  await api.submit(signal)
  await api.publish(signal)
  assert.deepEqual(calls, [
    [base + 'generation', 'GET', undefined], [base + 'generation', 'POST', undefined],
    [base + 'generation/retry', 'POST', undefined], [base + 'subtitle-segments/' + first.segment_id, 'PATCH', JSON.stringify(edit)],
    [base + 'review/confirmations', 'POST', JSON.stringify(confirm)],
    [base + 'review/submissions', 'POST', undefined], [base + 'publication', 'POST', undefined],
  ])
  assert.throws(() => videoTransport({ ...video, courseId: '../other' }), ApiError)
})

async function workspace(t) {
  const state = {
    item: { ...first }, failure: null, readError: null, left: [], prompts: 0, writes: 0, revisions: [],
  }
  const page = items => ({ items, page: 1, page_size: 200, total: items.length })
  const originalWindow = globalThis.window
  globalThis.window = { confirm() { state.prompts++; return true } }
  t.after(() => {
    if (originalWindow === undefined) delete globalThis.window
    else globalThis.window = originalWindow
  })
  t.mock.method(globalThis, 'fetch', async (_url, options) => {
    if (options.method !== 'GET') {
      state.writes++
      if (state.failure) throw state.failure
      const body = JSON.parse(options.body)
      state.item = { ...state.item, version: state.item.version + 1, text: body.text }
      state.revisions = [{ revision_id: 'revision' }]
      return Response.json({ segment: state.item, video_status: 'pending_review', content_version: state.item.version - 1,
        unconfirmed: { subtitle_segment: 2, chapter: 1 }, access_suspended: false })
    }
    if (state.readError) throw state.readError
    return Response.json({
      video: { video_id: video.id, duration_seconds: 12, video_status: 'pending_review', content_version: state.item.version - 1 },
      subtitle_segments: page([state.item, second]), chapters: page([]), revisions: state.revisions,
      unconfirmed: { subtitle_segment: 2, chapter: 1 },
    })
  })
  const ui = useReview(video, () => true, reason => state.left.push(reason))
  t.after(ui.dispose)
  await ui.refresh()
  ui.edit(ui.rows.value[0])
  ui.draft.value.text = '自己的修订'
  return { ui, state }
}

for (const action of ['取消', '切换章节', '按最新版重新编辑']) {
  test(`冲突重读后${action}解除本条编辑锁，保留其他审核操作`, async t => {
    const { ui, state } = await workspace(t)
    state.failure = new ApiError(409, 'CONTENT_CONFLICT')
    await ui.save()
    assert.equal(ui.locked.value, true)
    state.item = { ...state.item, version: 2, text: '最新修订' }
    await ui.refresh()
    assert.equal(ui.draft.value.text, '自己的修订')
    assert.equal(ui.current.value.version, 2)
    await ui.save()
    assert.equal(state.writes, 1)
    if (action === '取消') ui.clearEditor()
    if (action === '切换章节') ui.switchTo('chapter')
    if (action === '按最新版重新编辑') {
      ui.startLatest()
      assert.equal(ui.draft.value.text, '最新修订')
      assert.equal(state.prompts, 1)
    }
    assert.equal(ui.locked.value, false)
    assert.equal(ui.error.value, '')
  })
}

test('未核对的写入结果不能因关闭编辑器或读稿失败而解锁', async t => {
  const { ui, state } = await workspace(t)
  state.failure = new TypeError('offline')
  await ui.save()
  ui.clearEditor()
  state.readError = new ApiError(503)
  await ui.refresh()
  assert.equal(ui.locked.value, true)
  state.readError = null
  await ui.refresh()
  assert.equal(ui.locked.value, false)
})

test('同版本刷新复用新行，重复点同一 ID 只聚焦并保留输入', async t => {
  const { ui, state } = await workspace(t)
  const row = ui.original.value
  await ui.refresh()
  assert.notEqual(ui.original.value, row)
  assert.equal(ui.original.value, ui.rows.value[0])
  ui.edit(row)
  ui.edit(ui.rows.value[0])
  assert.equal(state.prompts, 0)
  assert.equal(ui.draft.value.text, '自己的修订')
  await ui.save()
  await new Promise(resolve => setImmediate(resolve))
  assert.match(ui.message.value, /本句第 2 版/)
  assert.equal(ui.book.value.revisions.length, 1)
  assert.equal(ui.historyStale.value, false)
})

test('无实际改动时不提示未保存，非法输入仍有离开保护', async t => {
  const { ui } = await workspace(t)
  ui.draft.value.text = ' ' + first.text + ' '
  ui.draft.value.end = '05'
  assert.equal(ui.dirty.value, false)
  assert.equal(ui.pending.value, null)
  ui.draft.value.end = ''
  assert.ok(ui.invalid.value)
  assert.ok(ui.dirty.value)
})

test('来源校验失败保留草稿和审核稿，媒体错误复核 503 不锁定编辑', async t => {
  const { ui, state } = await workspace(t)
  state.failure = new ApiError(403, 'ORIGIN_FORBIDDEN')
  await ui.save()
  assert.match(ui.error.value, /系统入口/)
  assert.deepEqual(state.left, [])
  state.readError = new ApiError(503)
  await ui.checkAccess()
  assert.equal(ui.draft.value.text, '自己的修订')
  assert.equal(ui.rows.value.length, 2)
  assert.equal(ui.locked.value, false)
  state.readError = new ApiError(403, 'FORBIDDEN')
  await ui.checkAccess()
  assert.equal(ui.draft.value, undefined)
  assert.equal(ui.book.value, undefined)
  assert.deepEqual(state.left, ['denied'])
})

test('发布冲突显示两类合法计数，异常响应不污染审核稿', async t => {
  const { ui, state } = await workspace(t)
  ui.clearEditor()
  const fail = unconfirmed => new ApiError(409, { code: 'CONTENT_NOT_CONFIRMED', unconfirmed })
  state.failure = fail({ subtitle_segment: -1, chapter: '坏数据' })
  await ui.publish()
  assert.deepEqual(ui.book.value.unconfirmed, { subtitle_segment: 2, chapter: 1 })
  await ui.refresh()
  state.failure = fail({ subtitle_segment: 4, chapter: 0 })
  await ui.publish()
  assert.match(ui.error.value, /字幕 4 句、章节 0 个/)
  assert.equal(ui.book.value.unconfirmed.chapter, 0)
})
