import assert from 'node:assert/strict'
import test from 'node:test'
import { setImmediate as flush } from 'node:timers/promises'

import { createGenerationQueue, createVideoGeneration } from '../src/videoGeneration.ts'

const video = { courseId: '11111111-1111-4111-8111-111111111111', id: '22222222-2222-4222-8222-222222222222' }
const base = `/api/courses/${video.courseId}/videos/${video.id}/`
const grant = {
  services: ['asr', 'llm'], data_categories: ['audio', 'subtitle_text'],
  recipients: { asr: 'bailian', llm: 'tongji' },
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
const partial = {
  ...saved, services: ['asr'], data_categories: ['audio'], recipients: { asr: 'bailian' }, purpose: 'subtitle_generation',
}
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
    recipients: { asr: 'bailian', llm: 'tongji' },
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
  assert.deepEqual(bodies[0].recipients, { asr: 'bailian', llm: 'tongji' })
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization', 'POST generation/retry'])
  assert.equal(state.attempt.attempt_no, 2)
})

test('只保存语音识别授权和撤销都不创建生成任务', async t => {
  const { state, calls, bodies } = setup(t, [
    draft, emptyScope, draft, emptyScope, partial, new Response(null, { status: 204 }),
  ])
  await state.refresh()
  assert.equal(await state.saveAuthorization(false, null), true)
  assert.deepEqual(calls.slice(2), ['GET generation', 'GET processing-authorization', 'POST processing-authorization'])
  assert.equal(state.allowed, false)
  assert.deepEqual(bodies, [{
    services: ['asr'], data_categories: ['audio'], recipients: { asr: 'bailian' },
    purpose: 'subtitle_generation', valid_until: null,
  }])
  assert.equal(await state.revokeAuthorization(), true)
  assert.equal(state.scope, null)
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization', 'DELETE processing-authorization'])
})

for (const [name, status, result, endpoint] of [
  ['首次生成', draft, freshTask, 'generation'],
  ['失败重试', failed, accepted, 'generation/retry'],
]) {
  test(name + '前遇到无接收平台的旧记录，只有重新确认后才写入新授权并提交', async t => {
    const old = { ...grant, authorization_id: 'legacy', recipients: null }
    const { state, calls, bodies } = setup(t, [status, old, status, old, saved, status, saved, result])
    await state.refresh()
    assert.equal(state.needsAuthorization, true)
    assert.match(state.problem, /没有记录接收平台.*重新确认/)
    await state.submit()
    assert.deepEqual(calls, ['GET generation', 'GET processing-authorization'])
    assert.equal(state.scope.recipients, null)
    await state.authorizeAndStart(null)
    assert.deepEqual(bodies[0].recipients, { asr: 'bailian', llm: 'tongji' })
    assert.deepEqual(writeCalls(calls), ['POST processing-authorization', 'POST ' + endpoint])
    assert.equal(state.progress, '处理中')
  })
}

test('已授权重试前复查发现语音接收平台不匹配，拦截重试并要求重新确认', async t => {
  const other = { ...saved, recipients: { asr: 'other', llm: 'tongji' } }
  const { state, calls } = setup(t, [failed, saved, failed, other])
  await state.refresh()
  assert.equal(state.allowed, true)
  await state.submit()
  assert.equal(state.needsAuthorization, true)
  assert.match(state.rejection, /接收平台.*不一致/)
  assert.deepEqual(writeCalls(calls), [])
})

test('授权保存后复查发现字幕接收平台不匹配，弹窗说明原因且不发起生成', async t => {
  const other = { ...saved, recipients: { asr: 'bailian', llm: 'other' } }
  const { state, calls } = setup(t, [draft, emptyScope, draft, emptyScope, saved, draft, other])
  await state.refresh()
  await state.authorizeAndStart(null)
  assert.match(state.rejection, /接收平台.*未提交/)
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization'])
})

test('仅保存语音识别授权时，回执缺少接收平台不能当作保存成功', async t => {
  const { state, calls } = setup(t, [draft, emptyScope, draft, emptyScope, { ...partial, recipients: null }])
  await state.refresh()
  assert.equal(await state.saveAuthorization(false, null), false)
  assert.equal(state.scopeLoaded, false)
  assert.match(state.error, /授权结果待核对/)
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization'])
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
  state.clearAuthorizationError()
  assert.equal(state.authorizationError, '')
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
  assert.match(state.rejection, /失效/)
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

for (const revoke of [false, true]) {
  const action = revoke ? '撤销' : '保存'
  test(action + '成功后连续刷新失败仍提示操作结果，恢复后只认最新授权', async t => {
    const { state, calls } = setup(t, [
      draft, ...(revoke ? [saved, new Response(null, { status: 204 })] : [emptyScope, draft, emptyScope, saved]),
      draft, denied(503, 'VIDEO_SERVICE_UNAVAILABLE'), () => { throw new Error('offline') },
      draft, revoke ? saved : emptyScope, draft, denied(503, 'VIDEO_SERVICE_UNAVAILABLE'),
    ])
    await state.refresh()
    assert.ok(await (revoke ? state.revokeAuthorization() : state.saveAuthorization(true, null)))
    for (let i = 0; i < 2; i++) {
      await state.refresh()
      assert.match(state.error, new RegExp('授权已' + action + '.*重新查询'))
      assert.equal(state.scopeLoaded, false)
      assert.equal(state.scope, null)
      assert.equal(state.canManage, false)
      assert.equal(state.allowed, false)
      await state.submit()
    }
    await state.refresh()
    assert.equal(state.error, '')
    assert.equal(state.allowed, revoke) // 刷新时另一页面已经反向操作。
    await state.refresh()
    assert.match(state.error, /暂时不可用/)
    assert.doesNotMatch(state.error, /授权已保存|授权已撤销/)
    assert.deepEqual(writeCalls(calls), [(revoke ? 'DELETE' : 'POST') + ' processing-authorization'])
  })
}

for (const step of ['进度', '授权']) {
  test('授权并生成时复查' + step + '失败，提示已保存但尚未提交，恢复后不自动生成', async t => {
    const { state, calls } = setup(t, [
      draft, emptyScope, draft, emptyScope, saved, ...(step === '授权' ? [draft] : []),
      denied(503, 'VIDEO_SERVICE_UNAVAILABLE'), draft, saved,
    ])
    await state.refresh()
    await state.authorizeAndStart(null)
    assert.match(state.error, /授权已保存.*生成尚未提交.*重新查询/)
    assert.equal(state.scopeLoaded, false)
    assert.equal(state.allowed, false)
    await state.submit()
    await state.refresh()
    assert.equal(state.error, '')
    assert.ok(state.allowed)
    assert.deepEqual(writeCalls(calls), ['POST processing-authorization'])
  })
}

for (const [name, initial, recovered] of [
  ['生成已开始', draft, { ...processing, generation: { ...processing.generation, ...freshTask } }],
  ['重试已完成', failed, ready],
]) {
  test(name + '，列表查到新进度后再断网不显示旧的未提交提示', async t => {
    const { state, calls } = setup(t, [
      initial, emptyScope, initial, emptyScope, saved, denied(503, 'VIDEO_SERVICE_UNAVAILABLE'),
      recovered, () => { throw new Error('offline') },
    ])
    state.setOpen(true)
    await flush()
    await state.authorizeAndStart(null)
    assert.match(state.error, /授权已保存.*尚未提交/)
    state.setOpen(false)
    await state.refresh()
    assert.equal(state.error, '')
    assert.equal(state.attempt.progress, recovered.generation.progress)
    await state.refresh()
    assert.equal(state.error, '进度查询失败，请重新查询。')
    assert.equal(state.allowed, false)
    assert.deepEqual(writeCalls(calls), ['POST processing-authorization'])
  })
}

test('授权复查断网后，列表查到正在处理就不再显示授权查询失败和未提交', async t => {
  const { state, calls } = setup(t, [
    draft, emptyScope, draft, emptyScope, saved, draft, () => { throw new Error('offline') }, processing,
  ])
  state.setOpen(true)
  await flush()
  await state.authorizeAndStart(null)
  assert.match(state.error, /授权已保存.*尚未提交.*授权查询失败/)
  state.setOpen(false)
  await state.refresh()
  assert.equal(state.progress, '处理中')
  assert.equal(state.error, '')
  assert.equal(state.scopeLoaded, false)
  assert.equal(state.canManage, false)
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization'])
})

test('保存回执丢失后，列表只读进度不能代替授权核对', async t => {
  const { state, calls } = setup(t, [ready, emptyScope, ready, emptyScope, () => { throw new Error('offline') }, ready])
  state.setOpen(true)
  await flush()
  assert.equal(await state.saveAuthorization(true, null), false)
  state.setOpen(false)
  await state.refresh()
  assert.match(state.error, /授权结果待核对/)
  assert.equal(state.canManage, false)
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization'])
})

test('详情查到新任务后即使授权查询失败，也不能提示生成尚未提交', async t => {
  const { state, calls } = setup(t, [
    draft, emptyScope, draft, emptyScope, saved, denied(503, 'VIDEO_SERVICE_UNAVAILABLE'),
    processing, denied(503, 'VIDEO_SERVICE_UNAVAILABLE'),
  ])
  state.setOpen(true)
  await flush()
  await state.authorizeAndStart(null)
  assert.match(state.error, /生成尚未提交/)
  await state.refresh()
  assert.equal(state.progress, '处理中')
  assert.equal(state.error, '视频处理服务暂时不可用，请稍后重新查询。')
  assert.equal(state.scopeLoaded, false)
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization'])
})

for (const [name, status, revoke] of [
  ['处理中撤销', processing, true],
  ['待审核时保存', ready, false],
  ['已发布时撤销', { ...ready, video_status: 'published' }, true],
]) {
  test(name + '授权，关闭详情并成功刷新列表后再遇 503 不显示旧回执', async t => {
    const { state, calls } = setup(t, [
      status, ...(revoke ? [saved, new Response(null, { status: 204 })] : [emptyScope, status, emptyScope, saved]),
      status, denied(503, 'VIDEO_SERVICE_UNAVAILABLE'),
    ])
    state.setOpen(true)
    await flush()
    assert.ok(await (revoke ? state.revokeAuthorization() : state.saveAuthorization(true, null)))
    state.setOpen(false)
    state.setVisible(true)
    await flush()
    assert.equal(state.error, '')
    assert.equal(state.publication, status.video_status)
    state.invalidate()
    await flush()
    assert.equal(state.error, '视频处理服务暂时不可用，请稍后重新查询。')
    assert.deepEqual(calls.slice(-2), ['GET generation', 'GET generation'])
    assert.deepEqual(writeCalls(calls), [(revoke ? 'DELETE' : 'POST') + ' processing-authorization'])
  })
}

test('再次保存前已在别处开始生成，拦截写入后轮询失败不带出旧回执', async t => {
  const { state, calls } = setup(t, [
    draft, emptyScope, draft, emptyScope, saved, processing, denied(503, 'VIDEO_SERVICE_UNAVAILABLE'),
  ])
  state.setOpen(true)
  await flush()
  assert.ok(await state.saveAuthorization(true, null))
  assert.equal(await state.saveAuthorization(false, null), false)
  assert.match(state.error, /正在处理，未修改授权/)
  state.setVisible(true)
  await flush()
  assert.equal(state.error, '视频处理服务暂时不可用，请稍后重新查询。')
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization'])
})

for (const [name, next, keepReceipt] of [
  ['同一任务仍在处理', processing, true],
  ['同一任务已完成', ready, false],
  ['进入下一次尝试', { ...processing, generation: { ...processing.generation, attempt_no: 3 } }, false],
]) {
  test('在详情中撤销后自动轮询，' + name + (keepReceipt ? '保留' : '清除') + '撤销提示', async t => {
    const { state, calls } = setup(t, [
      processing, saved, new Response(null, { status: 204 }), next, denied(503, 'VIDEO_SERVICE_UNAVAILABLE'),
    ])
    state.setOpen(true)
    await flush()
    assert.ok(await state.revokeAuthorization())
    state.setVisible(true)
    await flush()
    assert.equal(state.error, '')
    assert.deepEqual(state.attempt, next.generation)
    await state.refresh()
    assert.match(state.error, /暂时不可用/)
    assert.equal(state.error.includes('授权已撤销'), keepReceipt)
    assert.deepEqual(calls.slice(-2), ['GET generation', 'GET generation'])
    assert.deepEqual(writeCalls(calls), ['DELETE processing-authorization'])
  })
}

test('授权后重试前断网，恢复后保留原失败原因且不代替教师重试', async t => {
  const { state, calls } = setup(t, [
    failed, emptyScope, failed, emptyScope, saved, failed, () => { throw new Error('offline') }, failed, saved,
  ])
  await state.refresh()
  await state.authorizeAndStart(null)
  assert.match(state.error, /授权已保存.*重试尚未提交.*重新查询/)
  await state.submit()
  await state.refresh()
  assert.equal(state.reason, attempt.failure_reason)
  assert.equal(state.error, '')
  assert.ok(state.allowed)
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization'])
})

test('保存后复查失去课程权限，不展示或沿用上一次的授权结果', async t => {
  const { state, events } = setup(t, [
    draft, emptyScope, draft, emptyScope, saved, draft, denied(403, 'FORBIDDEN'), denied(503, 'VIDEO_SERVICE_UNAVAILABLE'),
  ])
  await state.refresh()
  await state.authorizeAndStart(null)
  assert.deepEqual(events, ['accessDenied'])
  assert.match(state.error, /没有处理该视频的权限/)
  await state.refresh()
  assert.doesNotMatch(state.error, /授权已保存/)
  assert.equal(state.allowed, false)
})

test('生成已发出但回执丢失时不误报尚未提交', async t => {
  const { state, calls } = setup(t, [
    draft, emptyScope, draft, emptyScope, saved, draft, saved, () => { throw new Error('offline') },
  ])
  await state.refresh()
  await state.authorizeAndStart(null)
  assert.match(state.error, /授权已保存.*提交结果待核对/)
  assert.doesNotMatch(state.error, /未提交/)
  await state.submit()
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization', 'POST generation'])
})

test('保存后撤销回执丢失，查询失败也不再展示上一次的保存结果', async t => {
  const { state, calls } = setup(t, [
    draft, emptyScope, draft, emptyScope, saved, () => { throw new Error('offline') },
    draft, denied(503, 'VIDEO_SERVICE_UNAVAILABLE'),
  ])
  await state.refresh()
  assert.ok(await state.saveAuthorization(true, null))
  assert.equal(await state.revokeAuthorization(), false)
  assert.match(state.error, /授权结果待核对/)
  await state.refresh()
  assert.doesNotMatch(state.error, /授权已保存|授权已撤销/)
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization', 'DELETE processing-authorization'])
})

test('授权保存后生成服务不可用，刷新后可以沿用授权而不重复确认', async t => {
  const { state, calls } = setup(t, [
    draft, emptyScope, draft, emptyScope, saved, draft, saved, denied(503, 'VIDEO_SERVICE_UNAVAILABLE'),
    draft, saved, draft, saved, freshTask,
  ])
  await state.refresh()
  await state.authorizeAndStart(null)
  assert.match(state.error, /新授权已保存.*暂时不可用/)
  assert.equal(state.allowed, false)
  await state.refresh()
  assert.ok(state.allowed)
  await state.submit()
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization', 'POST generation', 'POST generation'])
  assert.equal(state.progress, '处理中')
})

test('确认后授权降级为仅语音识别，提示范围不足并停止生成', async t => {
  const { state, calls } = setup(t, [draft, emptyScope, draft, emptyScope, saved, draft, partial])
  await state.refresh()
  await state.authorizeAndStart(null)
  assert.match(state.rejection, /未覆盖章节和摘要.*未提交/)
  assert.equal(state.needsAuthorization, true)
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization'])
})

for (const [code, message] of [
  ['AUTHORIZATION_EXPIRED', /过期/],
  ['AUTHORIZATION_MISSING', /未找到有效的外发授权/],
  ['AUTHORIZATION_SCOPE_INSUFFICIENT', /范围不足.*接收方和数据用途/],
]) {
  test('重新授权后重试被拒，保留供弹窗展示的原因 ' + code, async t => {
    const { state, calls } = setup(t, [
      failed, emptyScope, failed, emptyScope, saved, failed, saved, denied(409, code),
    ])
    await state.refresh()
    await state.authorizeAndStart(null)
    assert.equal(state.needsAuthorization, true)
    assert.match(state.rejection, message)
    assert.deepEqual(writeCalls(calls), ['POST processing-authorization', 'POST generation/retry'])
  })
}

test('写授权被拒时，等待课程权限复核期间仍有可见错误', async t => {
  const { state, events, calls } = setup(t, [draft, emptyScope, draft, emptyScope, denied(403, 'FORBIDDEN')])
  await state.refresh()
  await state.authorizeAndStart(null)
  assert.deepEqual(events, ['accessDenied'])
  assert.match(state.error, /没有处理该视频的权限/)
  assert.equal(state.canManage, false)
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization'])
})

for (const step of ['进度', '授权']) {
  test(step + '查询返回 503 时禁止管理，重新查询成功后恢复', async t => {
    const { state, calls } = setup(t, [
      draft, saved, ...(step === '授权' ? [draft] : []), denied(503, 'VIDEO_SERVICE_UNAVAILABLE'), draft, saved,
    ])
    await state.refresh()
    assert.equal(state.canManage, true)
    state.setOpen(true)
    await flush()
    assert.match(state.error, /暂时不可用/)
    assert.equal(state.canManage, false)
    assert.equal(state.scopeLoaded, false)
    assert.equal(state.scope, null)
    if (step === '进度') assert.equal(state.status, null)
    assert.equal(await state.saveAuthorization(false, null), false)
    assert.equal(await state.revokeAuthorization(), false)
    await state.refresh()
    assert.equal(state.canManage, true)
    assert.deepEqual(writeCalls(calls), [])
  })
}

test('撤销未返回时保持写入状态，避免重复撤销或刷新覆盖', async t => {
  const pending = Promise.withResolvers()
  const { state, calls } = setup(t, [processing, saved, () => pending.promise])
  state.setOpen(true)
  await flush()
  const request = state.revokeAuthorization()
  await flush()
  assert.equal(state.canManage, false)
  assert.equal(state.authorizing, true)
  state.invalidate()
  await state.refresh()
  assert.equal(await state.revokeAuthorization(), false)
  assert.equal(state.authorizing, true)
  assert.equal(state.error, '')
  pending.resolve(new Response(null, { status: 204 }))
  assert.equal(await request, true)
  assert.equal(state.authorizing, false)
  assert.equal(state.scope, null)
  assert.deepEqual(calls, ['GET generation', 'GET processing-authorization', 'DELETE processing-authorization'])
})

test('列表刷新会清除重试冲突，自动复查不会清除提示', async t => {
  const { state } = setup(t, [
    failed, saved, failed, saved, denied(409, 'TASK_NOT_RETRYABLE'), failed, saved, failed, saved,
  ])
  state.setVisible(true)
  await flush()
  await state.submit()
  assert.match(state.error, /当前无法重试/)
  state.invalidate()
  await flush()
  assert.equal(state.error, '')
  assert.equal(state.allowed, true)
})

test('仅保存授权前发现另一页面已开始生成，不覆盖运行中的授权', async t => {
  const { state, calls } = setup(t, [failed, saved, processing])
  await state.refresh()
  assert.equal(await state.saveAuthorization(false, null), false)
  assert.equal(state.progress, '处理中')
  assert.match(state.error, /未修改授权/)
  assert.deepEqual(calls, ['GET generation', 'GET processing-authorization', 'GET generation'])
})

test('仅保存授权前发现另一页面更新了授权，不覆盖新记录', async t => {
  const { state, calls } = setup(t, [draft, saved, draft, { ...saved, authorization_id: 'other' }])
  await state.refresh()
  assert.equal(await state.saveAuthorization(false, null), false)
  assert.match(state.error, /授权已变化/)
  assert.equal(state.scope.authorization_id, 'other')
  assert.deepEqual(writeCalls(calls), [])
})

test('授权成功后重试冲突，提示保存结果并允许刷新核对', async t => {
  const { state, calls } = setup(t, [
    failed, emptyScope, failed, emptyScope, saved, failed, saved,
    denied(409, 'TASK_NOT_RETRYABLE'), failed, saved,
  ])
  await state.refresh()
  await state.authorizeAndStart(null)
  assert.match(state.error, /新授权已保存.*当前无法重试/)
  assert.deepEqual(writeCalls(calls), ['POST processing-authorization', 'POST generation/retry'])
})
