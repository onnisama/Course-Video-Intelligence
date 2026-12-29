import assert from 'node:assert/strict'
import test from 'node:test'

import {
  ApiError,
  handleCourseFeedback,
  listCourseFeedback,
  submitCourseFeedback,
} from '../src/api.ts'

const COURSE_ID = '11111111-1111-4111-8111-111111111111'
const VIDEO_ID = '22222222-2222-4222-8222-222222222222'
const TARGET_ID = '33333333-3333-4333-8333-333333333333'
const FEEDBACK_ID = '44444444-4444-4444-8444-444444444444'

function withMockFetch(handler, run) {
  const original = globalThis.fetch
  globalThis.fetch = handler
  return Promise.resolve()
    .then(run)
    .finally(() => {
      globalThis.fetch = original
    })
}

test('listCourseFeedback 传递查询参数、禁缓存并解析完整响应', async () => {
  const calls = []
  await withMockFetch(async (url, options) => {
    calls.push({ url, options })
    return new Response(
      JSON.stringify({
        items: [
          {
            feedback_id: FEEDBACK_ID,
            target_type: 'subtitle_segment',
            target_id: TARGET_ID,
            video_id: VIDEO_ID,
            video_title: '第 3 讲 偏微分方程',
            target_excerpt: '偏微分方程数值解',
            content: '术语识别错误',
            status: 'pending',
            submitted_by: 'student1',
            submitted_at: '2026-12-29T08:00:00Z',
            handled_by: null,
            handled_at: null,
          },
        ],
        page: 2,
        page_size: 20,
        total: 21,
        pending_total: 5,
      }),
      { status: 200, headers: { 'Content-Type': 'application/json' } },
    )
  }, async () => {
    const result = await listCourseFeedback(COURSE_ID, {
      status: 'all',
      targetType: 'subtitle_segment',
      videoId: VIDEO_ID,
      page: 2,
      pageSize: 20,
    })
    assert.equal(
      calls[0].url,
      `/api/courses/${COURSE_ID}/feedback?status=all&target_type=subtitle_segment&video_id=${VIDEO_ID}&page=2&page_size=20`,
    )
    assert.equal(calls[0].options.cache, 'no-store')
    assert.equal(result.total, 21)
    assert.equal(result.pendingTotal, 5)
    assert.equal(result.items[0].feedbackId, FEEDBACK_ID)
    assert.equal(result.items[0].submittedBy, 'student1')
    assert.equal(result.items[0].handledBy, null)
  })
})

test('listCourseFeedback 拒绝非法 UUID 与矛盾的处理状态响应', async () => {
  await assert.rejects(
    () => listCourseFeedback('bad-course-id'),
    (error) => error instanceof ApiError && error.status === 422 && error.code === 'INVALID_REQUEST',
  )
  await assert.rejects(
    () => listCourseFeedback(COURSE_ID, { videoId: 'bad-video-id' }),
    (error) => error instanceof ApiError && error.status === 422 && error.code === 'INVALID_REQUEST',
  )

  await withMockFetch(async () => new Response(
    JSON.stringify({
      items: [
        {
          feedback_id: FEEDBACK_ID,
          target_type: 'chapter',
          target_id: TARGET_ID,
          video_id: VIDEO_ID,
          video_title: '标题',
          target_excerpt: '摘录',
          content: '说明',
          status: 'handled',
          submitted_by: 'student1',
          submitted_at: '2026-12-29T08:00:00Z',
          handled_by: null,
          handled_at: null,
        },
      ],
      page: 1,
      page_size: 50,
      total: 1,
      pending_total: 0,
    }),
    { status: 200, headers: { 'Content-Type': 'application/json' } },
  ), async () => {
    await assert.rejects(() => listCourseFeedback(COURSE_ID), /处理状态/)
  })
})

test('submitCourseFeedback 解析成功响应与 409 FEEDBACK_ALREADY_PENDING 详情', async () => {
  await withMockFetch(async (url, options) => {
    assert.equal(url, `/api/courses/${COURSE_ID}/feedback`)
    assert.equal(options.method, 'POST')
    assert.equal(options.cache, 'no-store')
    assert.deepEqual(JSON.parse(options.body), {
      target_type: 'chapter',
      target_id: TARGET_ID,
      content: '起止时间有误',
    })
    return new Response(
      JSON.stringify({
        feedback_id: FEEDBACK_ID,
        target_type: 'chapter',
        target_id: TARGET_ID,
        content: '起止时间有误',
        status: 'pending',
        submitted_at: '2026-12-29T08:00:00Z',
      }),
      { status: 201, headers: { 'Content-Type': 'application/json' } },
    )
  }, async () => {
    const created = await submitCourseFeedback(COURSE_ID, {
      targetType: 'chapter',
      targetId: TARGET_ID,
      content: '起止时间有误',
    })
    assert.equal(created.feedbackId, FEEDBACK_ID)
    assert.equal(created.status, 'pending')
  })

  await withMockFetch(async () => new Response(
    JSON.stringify({ detail: { code: 'FEEDBACK_ALREADY_PENDING', feedback_id: FEEDBACK_ID } }),
    { status: 409, headers: { 'Content-Type': 'application/json' } },
  ), async () => {
    await assert.rejects(
      () => submitCourseFeedback(COURSE_ID, { targetType: 'chapter', targetId: TARGET_ID, content: '重复' }),
      (error) => error instanceof ApiError
        && error.status === 409
        && error.code === 'FEEDBACK_ALREADY_PENDING'
        && error.detail.feedback_id === FEEDBACK_ID,
    )
  })
})

test('handleCourseFeedback 发送 PATCH 并解析处理人与处理时间', async () => {
  await withMockFetch(async (url, options) => {
    assert.equal(url, `/api/courses/${COURSE_ID}/feedback/${FEEDBACK_ID}`)
    assert.equal(options.method, 'PATCH')
    assert.equal(options.cache, 'no-store')
    assert.deepEqual(JSON.parse(options.body), { status: 'handled' })
    return new Response(
      JSON.stringify({
        feedback_id: FEEDBACK_ID,
        status: 'handled',
        handled_by: 'assistant1',
        handled_at: '2026-12-29T08:30:00Z',
      }),
      { status: 200, headers: { 'Content-Type': 'application/json' } },
    )
  }, async () => {
    const handled = await handleCourseFeedback(COURSE_ID, FEEDBACK_ID)
    assert.deepEqual(handled, {
      feedbackId: FEEDBACK_ID,
      status: 'handled',
      handledBy: 'assistant1',
      handledAt: '2026-12-29T08:30:00Z',
    })
  })
})

test('反馈 API 拒绝非法参数、畸形响应，并准确传播 HTTP 错误码', async () => {
  await assert.rejects(
    () => submitCourseFeedback(COURSE_ID, { targetType: 'chapter', targetId: 'bad-id', content: '说明' }),
    (error) => error instanceof ApiError && error.status === 422 && error.code === 'INVALID_REQUEST',
  )
  await assert.rejects(
    () => handleCourseFeedback(COURSE_ID, 'bad-feedback-id'),
    (error) => error instanceof ApiError && error.status === 422 && error.code === 'INVALID_REQUEST',
  )

  // pending 却携带 handled_by / handled_at -> 拒绝
  await withMockFetch(async () => new Response(
    JSON.stringify({
      items: [
        {
          feedback_id: FEEDBACK_ID,
          target_type: 'subtitle_segment',
          target_id: TARGET_ID,
          video_id: VIDEO_ID,
          video_title: '标题',
          target_excerpt: '摘录',
          content: '说明',
          status: 'pending',
          submitted_by: 'student1',
          submitted_at: '2026-12-29T08:00:00Z',
          handled_by: 'ta1',
          handled_at: null,
        },
      ],
      page: 1,
      page_size: 50,
      total: 1,
      pending_total: 1,
    }),
    { status: 200, headers: { 'Content-Type': 'application/json' } },
  ), async () => {
    await assert.rejects(() => listCourseFeedback(COURSE_ID), /处理状态/)
  })

  // 缺失分页字段 -> 拒绝
  await withMockFetch(async () => new Response(
    JSON.stringify({ items: [], page: 1 }),
    { status: 200, headers: { 'Content-Type': 'application/json' } },
  ), async () => {
    await assert.rejects(() => listCourseFeedback(COURSE_ID), /列表响应/)
  })

  // PATCH 缺少 handled_by -> 拒绝
  await withMockFetch(async () => new Response(
    JSON.stringify({ feedback_id: FEEDBACK_ID, status: 'handled', handled_by: '', handled_at: '2026-12-29T08:30:00Z' }),
    { status: 200, headers: { 'Content-Type': 'application/json' } },
  ), async () => {
    await assert.rejects(() => handleCourseFeedback(COURSE_ID, FEEDBACK_ID), /处理响应/)
  })

  // 错误码传播（401 / 403 / 404 / 503）
  for (const [status, code] of [
    [401, 'AUTH_REQUIRED'],
    [403, 'FORBIDDEN'],
    [404, 'FEEDBACK_NOT_FOUND'],
    [503, 'COURSE_UNAVAILABLE'],
  ]) {
    await withMockFetch(async () => new Response(
      JSON.stringify({ detail: { code } }),
      { status, headers: { 'Content-Type': 'application/json' } },
    ), async () => {
      await assert.rejects(
        () => handleCourseFeedback(COURSE_ID, FEEDBACK_ID),
        (error) => error instanceof ApiError && error.status === status && error.code === code,
      )
    })
  }
})
