import assert from 'node:assert/strict'
import test from 'node:test'
import { ApiError, videoTransport } from '../src/api.ts'
import { acceptsAttempt, canStart, generationApi, permitsGeneration } from '../src/generation.ts'
import { canSeek, changes, draftOf, indexTimeline, shortcutAllowed, sourceLabel, timecode, validateDraft } from '../src/review.ts'
import { chronological, loadManuscript, reviewApi } from '../src/reviewApi.ts'

const video = { courseId: '11111111-1111-4111-8111-111111111111', id: '22222222-2222-4222-8222-222222222222' }
const first = { segment_id: '55555555-5555-4555-8555-555555555555', sequence_no: 1, version: 1,
  text: '今天介绍软件测试的目的。', confirmation: 'pending', start_seconds: 0, end_seconds: 5 }
const second = { ...first, segment_id: '66666666-6666-4666-8666-666666666666', sequence_no: 2,
  text: '我们用一个例子说明边界值测试。', start_seconds: 5, end_seconds: 12 }
const signal = new AbortController().signal

test('生成只能使用未过期的完整授权，未生成或明确失败时允许提交', () => {
  const scope = { services: ['asr', 'llm'], data_categories: ['audio', 'subtitle_text'],
    purpose: 'subtitle_and_chapter_generation', valid_until: null, revoked_at: null }
  assert.ok(permitsGeneration(scope, 0))
  for (const change of [{ services: ['asr'] }, { data_categories: ['audio'] }, { revoked_at: 'revoked' },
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
  assert.equal(sourceLabel(first), 'AI 自动生成 · 待审核')
  assert.equal(sourceLabel({ ...second, version: 2, confirmation: 'confirmed' }), '人工已修订 · 已确认')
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
