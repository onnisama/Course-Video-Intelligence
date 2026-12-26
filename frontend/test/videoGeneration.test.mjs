import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate as flush } from 'node:timers/promises'

import { createGenerationQueue, createVideoGeneration } from '../src/videoGeneration.ts'

const video = { courseId: '11111111-1111-4111-8111-111111111111', id: '22222222-2222-4222-8222-222222222222' }
const base = `/api/courses/${video.courseId}/videos/${video.id}/`
const grant = {
  services: ['asr', 'llm'], data_categories: ['audio', 'subtitle_text'],
  purpose: 'subtitle_and_chapter_generation', valid_until: null, revoked_at: null,
}
const draft = { generation: null, video_status: 'draft' }
const attempt = { task_id: 'first', attempt_no: 1, progress: 'failed', failure_reason: '语音识别服务超时。' }
const failed = { ...draft, generation: attempt }
const accepted = { task_id: 'retry', attempt_no: 2 }
const processing = { ...draft, generation: { ...accepted, progress: 'processing', failure_reason: null } }
const ready = { video_status: 'pending_review', generation: { ...accepted, progress: 'succeeded', failure_reason: null } }
const denied = (status, code) => Response.json({ detail: { code } }, { status })

function setup(t, responses) {
  const calls = []
  const events = []
  const bodies = []
  t.mock.method(globalThis, 'fetch', async (url, { method = 'GET', signal, body }) => {
    if (body) bodies.push(JSON.parse(body))
    calls.push(method + ' ' + (url.startsWith(base) ? url.slice(base.length) : url))
    const next = responses.shift()
    if (typeof next === 'function') return next(signal)
    return next instanceof Response ? next : Response.json(next)
  })
  const state = createVideoGeneration(video, {
    enqueue: createGenerationQueue(),
    sessionExpired: () => events.push('sessionExpired'),
    accessDenied: () => events.push('accessDenied'),
  })
  t.after(() => state.dispose())
  return { state, calls, events, bodies }
}

test('失败与草稿分开显示，连续点击只重试一次，成功后进入待审核', async t => {
  const { state, calls } = setup(t, [failed, grant, failed, grant, Response.json(accepted, { status: 202 }), ready])
  await state.refresh()
  assert.equal(state.progress, '生成失败')
  assert.equal(state.status.video_status, 'draft')
  assert.equal(state.reason, attempt.failure_reason)
  assert.equal(state.action, '使用原视频重试')
  assert.ok(state.allowed)
  await Promise.all([state.submit(), state.submit()])
  assert.equal(state.progress, '处理中')
  assert.equal(state.reason, '')
  assert.equal(state.allowed, false)
  await state.refresh()
  await state.submit()
  assert.equal(state.progress, '已就绪')
  assert.equal(state.status.video_status, 'pending_review')
  assert.deepEqual(calls, [
    'GET generation', 'GET processing-authorization', 'GET generation', 'GET processing-authorization',
    'POST generation/retry', 'GET generation',
  ])
})

test('从未生成的草稿获得完整授权后只能首次生成，不能调用重试', async t => {
  const { state, calls } = setup(t, [draft, { authorization: null }, draft, grant, { task_id: 'new', attempt_no: 1 }])
  await state.refresh()
  assert.equal(state.progress, '尚未生成')
  assert.equal(state.allowed, false)
  state.setScope(grant)
  assert.equal(state.action, '生成字幕与章节')
  await state.submit()
  assert.equal(calls.at(-1), 'POST generation')
  assert.equal(state.progress, '处理中')
})

test('范围不完整、过期、撤销或保存结果未知都不能继续提交', async t => {
  const { state, calls } = setup(t, [failed, grant])
  await state.refresh()
  for (const [patch, message] of [
    [{ services: ['asr'] }, /字幕处理/], [{ data_categories: ['audio'] }, /字幕文本/],
    [{ purpose: 'subtitle_generation' }, /用途/], [{ valid_until: '2000-01-01T00:00:00Z' }, /过期/],
    [{ revoked_at: '2026-01-01T00:00:00Z' }, /无有效/],
  ]) {
    state.setScope({ ...grant, ...patch })
    assert.match(state.problem, message)
    if (patch.valid_until) assert.ok(state.expired)
    await state.submit()
  }
  state.setScope(grant)
  state.setAuthorizing(true)
  await state.submit()
  state.uncertain()
  await state.submit()
  assert.equal(state.allowed, false)
  assert.match(state.error, /待核对/)
  assert.equal(calls.length, 2)
})

test('显示重试后授权被撤销，提交前重新读取并拦截', async t => {
  const { state, calls } = setup(t, [failed, grant, failed, { authorization: null }])
  await state.refresh()
  await state.submit()
  assert.equal(state.allowed, false)
  assert.match(state.problem, /失效/)
  assert.equal(state.reason, attempt.failure_reason)
  assert.equal(calls.filter(call => call.startsWith('POST')).length, 0)
})

test('别处已发起新尝试，即使再次失败也不能代替用户重试新任务', async t => {
  const { state, calls } = setup(t, [failed, grant, { ...draft, generation: { ...attempt, ...accepted } }])
  await state.refresh()
  await state.submit()
  assert.equal(state.attempt.attempt_no, 2)
  assert.match(state.error, /任务已变化/)
  assert.equal(state.allowed, false)
  assert.equal(calls.length, 3)
})

test('后端拒绝重试后只读复查一次，仍失败时保留原因并阻止再次提交', async t => {
  const { state, calls } = setup(t, [failed, grant, failed, grant, denied(409, 'TASK_NOT_RETRYABLE'), failed, grant])
  await state.refresh()
  await state.submit()
  await state.submit()
  assert.match(state.error, /原视频/)
  assert.equal(state.reason, attempt.failure_reason)
  assert.deepEqual(calls.slice(4), ['POST generation/retry', 'GET generation', 'GET processing-authorization'])
})

test('最后受理时授权已失效，需重新授权，不能沿用原记录', async t => {
  const { state } = setup(t, [failed, grant, failed, grant, denied(409, 'AUTHORIZATION_EXPIRED')])
  await state.refresh()
  await state.submit()
  assert.equal(state.allowed, false)
  assert.equal(state.scope, null)
  assert.match(state.problem, /过期/)
  state.setScope(grant)
  assert.ok(state.allowed)
})

test('提交中断后只允许重新查询，查到处理中不重复发起', async t => {
  const { state, calls } = setup(t, [failed, grant, failed, grant, () => { throw new Error('offline') }, processing])
  await state.refresh()
  await state.submit()
  assert.match(state.error, /提交结果待核对/)
  await state.submit()
  await state.refresh()
  assert.equal(state.progress, '处理中')
  assert.equal(state.error, '')
  assert.equal(calls.filter(c => c.startsWith('POST')).length, 1)
})

test('无权限或会话过期时移交课程页处理，不开放生成', async t => {
  const { state, events } = setup(t, [failed, grant, failed, denied(403, 'FORBIDDEN'), denied(401, 'UNAUTHORIZED')])
  await state.refresh()
  await state.submit()
  assert.equal(state.allowed, false)
  await state.refresh()
  assert.deepEqual(events, ['accessDenied', 'sessionExpired'])
})

test('授权服务不可用时仍展示失败原因，旧进度或异常响应不能触发提交', async t => {
  const { state, calls } = setup(t, [
    failed, denied(500, 'ERROR'), draft, { ...draft, generation: { ...attempt, progress: 'unknown' } },
    { ...failed, video_status: 'published' },
  ])
  await state.refresh()
  assert.equal(state.reason, attempt.failure_reason)
  assert.match(state.error, /授权查询失败/)
  for (let i = 0; i < 2; i++) {
    await state.refresh()
    assert.equal(state.progress, '状态未知')
    assert.equal(state.allowed, false)
  }
  await state.refresh()
  assert.equal(state.status.video_status, 'published')
  await state.submit()
  assert.equal(calls.length, 5)
})

test('生成成功后临时无法读取进度，保留已确认的发布状态', async t => {
  const { state } = setup(t, [ready, denied(500, 'ERROR')])
  await state.refresh()
  await state.refresh()
  assert.equal(state.progress, '状态未知')
  assert.equal(state.publication, 'pending_review')
  assert.equal(state.allowed, false)
})

test('刷新列表后旧响应不能覆盖最新状态，离开课程后不再请求', async t => {
  const late = Promise.withResolvers()
  const { state, calls } = setup(t, [() => late.promise, ready])
  state.setVisible(true)
  state.invalidate()
  await flush()
  assert.equal(state.progress, '已就绪')
  late.resolve(Response.json(failed))
  await flush()
  assert.equal(state.status.video_status, 'pending_review')
  state.dispose()
  await state.refresh()
  assert.equal(calls.length, 2)
})

test('课程内限制并发，同一待处理行只排一次，已离开视口的行跳过', async t => {
  const enqueue = createGenerationQueue(1)
  const gate = Promise.withResolvers()
  const jobs = []
  enqueue(() => gate.promise)
  const state = createVideoGeneration(video, { enqueue })
  t.after(() => state.dispose())
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json(ready))
  state.setVisible(true)
  state.setVisible(false)
  const next = async () => { jobs.push('next') }
  enqueue(next)
  enqueue(next)
  assert.deepEqual(jobs, [])
  gate.resolve()
  await flush()
  assert.deepEqual(jobs, ['next'])
  assert.equal(fetch.mock.callCount(), 0)
})

const emptyScope = { authorization: null }
const saved = { ...grant, authorization_id: 'saved-authorization' }
const freshTask = { task_id: 'new-task', attempt_no: 1 }
const writeCalls = calls => calls.filter(c => !c.startsWith('GET'))

test('一次确认按顺序保存完整授权并开始生成，连点不重复写入', async t => {
  const { state, calls, bodies } = setup(t, [
    draft, emptyScope, draft, emptyScope, saved, draft, saved, freshTask,
  ])
  await state.refresh()
  assert.equal(state.needsAuthorization, true)
  await Promise.all([state.authorizeAndStart(null), state.authorizeAndStart(null)])
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization', 'POST generation'])
  assert.deepEqual(bodies, [{
    services: ['asr', 'llm'], data_categories: ['audio', 'subtitle_text'],
    purpose: 'subtitle_and_chapter_generation', valid_until: null,
  }])
  assert.equal(state.progress, '处理中')
  assert.equal(state.status.video_status, 'draft')
  assert.equal(state.busy, false)
})

test('失败后重新授权直接重试原视频，保留教师设定的期限', async t => {
  const until = new Date(Date.now() + 3600000).toISOString()
  const limited = { ...saved, valid_until: until }
  const { state, calls, bodies } = setup(t, [
    failed, emptyScope, failed, emptyScope, limited, failed, limited, accepted,
  ])
  await state.refresh()
  await state.authorizeAndStart(until)
  assert.equal(bodies[0].valid_until, until)
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization', 'POST generation/retry'])
  assert.equal(state.attempt.attempt_no, 2)
})

test('只保存语音识别授权和撤销都不创建生成任务', async t => {
  const partial = { ...saved, services: ['asr'], data_categories: ['audio'], purpose: 'subtitle_generation' }
  const { state, calls, bodies } = setup(t, [draft, emptyScope, partial, new Response(null, { status: 204 })])
  await state.refresh()
  assert.equal(await state.saveAuthorization(false, null), true)
  assert.equal(state.allowed, false)
  assert.deepEqual(bodies, [{
    services: ['asr'], data_categories: ['audio'], purpose: 'subtitle_generation', valid_until: null,
  }])
  assert.equal(await state.revokeAuthorization(), true)
  assert.equal(state.scope, null)
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization', 'DELETE processing-authorization'])
})

test('保存前发现任务变化，不更换已绑定的授权或重试其他任务', async t => {
  const { state, calls } = setup(t, [failed, emptyScope, processing])
  await state.refresh()
  await state.authorizeAndStart(null)
  assert.deepEqual(writeCalls(calls), [])
  assert.match(state.error, /已变化/)
  assert.equal(state.progress, '处理中')
})

test('授权保存失败或回执无法确认时停止，不提交生成', async t => {
  const { state, calls } = setup(t, [
    draft, emptyScope, draft, emptyScope, denied(422, 'INVALID_REQUEST'),
    draft, emptyScope, () => { throw new Error('offline') },
  ])
  await state.refresh()
  await state.authorizeAndStart(null)
  assert.match(state.authorizationError, /未保存/)
  await state.authorizeAndStart(null)
  assert.match(state.error, /授权结果待核对/)
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization', 'POST processing-authorization'])
})

test('授权写入后若被撤销，即使是同一视频也不继续生成', async t => {
  const { state, calls } = setup(t, [draft, emptyScope, draft, emptyScope, saved, draft, emptyScope])
  await state.refresh()
  await state.authorizeAndStart(null)
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization'])
  assert.equal(state.allowed, false)
  assert.match(state.problem, /失效/)
})

test('保存后另一份有效授权取代教师刚确认的记录，停止自动提交', async t => {
  const { state, calls } = setup(t, [
    draft, emptyScope, draft, emptyScope, saved, draft, { ...saved, authorization_id: 'other' },
  ])
  await state.refresh()
  await state.authorizeAndStart(null)
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization'])
  assert.match(state.error, /授权已变化/)
})

test('授权保存后生成服务不可用，刷新后可以沿用授权而不重复确认', async t => {
  const { state, calls } = setup(t, [
    draft, emptyScope, draft, emptyScope, saved, draft, saved, denied(503, 'VIDEO_SERVICE_UNAVAILABLE'),
    draft, saved, draft, saved, freshTask,
  ])
  await state.refresh()
  await state.authorizeAndStart(null)
  assert.match(state.error, /暂时不可用/)
  assert.equal(state.allowed, false)
  await state.refresh()
  assert.ok(state.allowed)
  await state.submit()
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization', 'POST generation', 'POST generation'])
  assert.equal(state.progress, '处理中')
})
