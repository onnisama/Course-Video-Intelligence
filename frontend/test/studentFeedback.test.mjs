import assert from 'node:assert/strict'
import test from 'node:test'

import { ApiError } from '../src/api.ts'
import {
  countFeedbackChars,
  STUDENT_FEEDBACK_MAX_LENGTH,
  useStudentFeedback,
  validateFeedbackContent,
} from '../src/useStudentFeedback.ts'

const courseId = '11111111-1111-4111-8111-111111111111'
const videoId = '22222222-2222-4222-8222-222222222222'
const segmentTarget = {
  targetType: 'subtitle_segment',
  targetId: '33333333-3333-4333-8333-333333333331',
  videoId,
  title: '第一讲 · 0:05.500',
  excerpt: '偏微分方程数值解',
}
const chapterTarget = {
  targetType: 'chapter',
  targetId: '44444444-4444-4444-8444-444444444441',
  videoId,
  title: '第一讲 · 5:00',
  excerpt: '有限差分法',
}

function createHarness(overrides = {}) {
  const denied = []
  const unavailable = []
  const targetNotFound = []
  const calls = []
  let active = true
  let handler = async (cId, input, signal) => {
    calls.push({ courseId: cId, input, signal })
    return {
      feedbackId: '55555555-5555-4555-8555-555555555555',
      targetType: input.targetType,
      targetId: input.targetId,
      content: input.content,
      status: 'pending',
      submittedAt: '2027-01-01T08:00:00Z',
    }
  }
  const fb = useStudentFeedback({
    courseId: () => courseId,
    isCurrentSession: () => active,
    submitFeedback: (cId, input, signal) => handler(cId, input, signal),
    onDenied: status => denied.push(status),
    onUnavailable: (vId, tType) => unavailable.push({ videoId: vId, targetType: tType }),
    onTargetNotFound: target => targetNotFound.push(target),
    ...overrides,
  })
  return {
    fb,
    denied,
    unavailable,
    targetNotFound,
    calls,
    setActive: value => { active = value },
    setHandler: fn => { handler = fn },
  }
}

test('countFeedbackChars 与 validateFeedbackContent 覆盖空白、空字符、Unicode 码点与 200/201 边界', () => {
  assert.equal(countFeedbackChars('  你好\u3000'), 2)
  assert.equal(countFeedbackChars('😀'.repeat(200)), 200)

  for (const blank of ['', '   ', '\t\n\r', '\u3000\u00a0']) {
    const res = validateFeedbackContent(blank)
    assert.equal(res.valid, false)
    assert.equal(res.reason, '请输入反馈说明')
  }
  const withNul = validateFeedbackContent('正常文本\0注入')
  assert.equal(withNul.valid, false)
  assert.equal(withNul.reason, '反馈说明不能包含空字符')

  assert.deepEqual(validateFeedbackContent('  错别字  '), { valid: true, cleaned: '错别字', length: 3 })
  assert.equal(validateFeedbackContent('测'.repeat(STUDENT_FEEDBACK_MAX_LENGTH)).valid, true)
  assert.equal(validateFeedbackContent('😀'.repeat(STUDENT_FEEDBACK_MAX_LENGTH)).valid, true)
  const over = validateFeedbackContent('测'.repeat(STUDENT_FEEDBACK_MAX_LENGTH + 1))
  assert.equal(over.valid, false)
  assert.match(over.reason, /200/)
})

test('对字幕片段和章节分别提交成功并记录 pendingKeys，不影响其他目标', async () => {
  const { fb, calls } = createHarness()
  fb.open(segmentTarget)
  fb.content.value = '  术语识别错误  '
  assert.equal(await fb.submit(), true)
  assert.equal(calls.length, 1)
  assert.deepEqual(calls[0].input, {
    targetType: 'subtitle_segment',
    targetId: segmentTarget.targetId,
    content: '术语识别错误',
  })
  assert.equal(fb.activeTarget.value, null)
  assert.equal(fb.isTargetPending('subtitle_segment', segmentTarget.targetId), true)
  assert.equal(fb.isTargetPending('chapter', chapterTarget.targetId), false)
  assert.equal(fb.notice.value?.tone, 'success')
  assert.match(fb.notice.value?.message ?? '', /已提交/)

  fb.open(chapterTarget)
  fb.content.value = '章节起点有偏差'
  assert.equal(await fb.submit(), true)
  assert.equal(calls.length, 2)
  assert.equal(fb.isTargetPending('chapter', chapterTarget.targetId), true)
})

test('前端拦截空内容、超 200 字及含空字符时零网络请求', async () => {
  const { fb, calls } = createHarness()
  fb.open(segmentTarget)
  for (const invalid of ['', '  \u3000\n ', 'a\0b', '字'.repeat(201)]) {
    fb.content.value = invalid
    assert.equal(await fb.submit(), false)
    assert.ok(fb.error.value.length > 0)
  }
  assert.equal(calls.length, 0)
})

test('409 FEEDBACK_ALREADY_PENDING 标记当前目标并保留提示，不锁定其他目标', async () => {
  const { fb, setHandler } = createHarness()
  setHandler(async () => { throw new ApiError(409, 'FEEDBACK_ALREADY_PENDING') })
  fb.open(segmentTarget)
  fb.content.value = '重复反馈测试'
  assert.equal(await fb.submit(), false)
  assert.equal(fb.isTargetPending('subtitle_segment', segmentTarget.targetId), true)
  assert.equal(fb.isTargetPending('chapter', chapterTarget.targetId), false)
  assert.match(fb.error.value, /已有未处理的反馈/)
  fb.close()
  assert.equal(fb.activeTarget.value, null)
})

test('409 CONTENT_NOT_PUBLISHED 关闭弹窗并触发 onUnavailable', async () => {
  const { fb, unavailable, setHandler } = createHarness()
  setHandler(async () => { throw new ApiError(409, 'CONTENT_NOT_PUBLISHED') })
  fb.open(segmentTarget)
  fb.content.value = '反馈'
  assert.equal(await fb.submit(), false)
  assert.equal(fb.activeTarget.value, null)
  assert.equal(fb.notice.value?.tone, 'warning')
  assert.deepEqual(unavailable, [{ videoId, targetType: 'subtitle_segment' }])
})

test('404 TARGET_NOT_FOUND 提示并触发 onTargetNotFound', async () => {
  const { fb, targetNotFound, setHandler } = createHarness()
  setHandler(async () => { throw new ApiError(404, 'TARGET_NOT_FOUND') })
  fb.open(chapterTarget)
  fb.content.value = '章节内容错误'
  assert.equal(await fb.submit(), false)
  assert.match(fb.error.value, /目标内容暂不可用/)
  assert.deepEqual(targetNotFound, [chapterTarget])
})

test('403 FORBIDDEN 和 401 AUTH_REQUIRED 清空状态并触发 onDenied；403 ORIGIN_FORBIDDEN 不登出', async () => {
  const { fb, denied, setHandler } = createHarness()
  setHandler(async () => { throw new ApiError(403, 'ORIGIN_FORBIDDEN') })
  fb.open(segmentTarget)
  fb.content.value = '来源测试'
  assert.equal(await fb.submit(), false)
  assert.deepEqual(denied, [])
  assert.match(fb.error.value, /来源校验失败/)

  setHandler(async () => { throw new ApiError(403, 'FORBIDDEN') })
  assert.equal(await fb.submit(), false)
  assert.deepEqual(denied, [403])
  assert.equal(fb.activeTarget.value, null)

  fb.open(segmentTarget)
  fb.content.value = '过期测试'
  setHandler(async () => { throw new ApiError(401, 'AUTH_REQUIRED') })
  assert.equal(await fb.submit(), false)
  assert.deepEqual(denied, [403, 401])
  assert.equal(fb.activeTarget.value, null)
})

test('503 服务故障保留用户输入且不自动重试，支持手动重试成功', async () => {
  let attempt = 0
  const { fb, calls, setHandler } = createHarness()
  setHandler(async (cId, input, signal) => {
    calls.push({ courseId: cId, input, signal })
    attempt += 1
    if (attempt === 1) throw new ApiError(503, 'COURSE_UNAVAILABLE')
    return {
      feedbackId: '55555555-5555-4555-8555-555555555555',
      targetType: input.targetType,
      targetId: input.targetId,
      content: input.content,
      status: 'pending',
      submittedAt: '2027-01-01T08:00:00Z',
    }
  })
  fb.open(segmentTarget)
  fb.content.value = '保留我'
  assert.equal(await fb.submit(), false)
  assert.equal(calls.length, 1)
  assert.equal(fb.content.value, '保留我')
  assert.match(fb.error.value, /服务暂不可用/)
  assert.equal(await fb.submit(), true)
  assert.equal(calls.length, 2)
  assert.equal(fb.isTargetPending('subtitle_segment', segmentTarget.targetId), true)
})

test('提交在途时防重复提交与防切换/关闭目标，reset 后迟到响应被忽略', async () => {
  let resolveSubmit
  const { fb, calls, setHandler } = createHarness()
  setHandler(async (cId, input, signal) => {
    calls.push({ courseId: cId, input, signal })
    return new Promise(resolve => { resolveSubmit = resolve })
  })
  fb.open(segmentTarget)
  fb.content.value = '并发测试'
  const firstPromise = fb.submit()
  assert.equal(fb.submitting.value, true)
  assert.equal(await fb.submit(), false)
  fb.open(chapterTarget)
  fb.close()
  assert.equal(fb.activeTarget.value?.targetId, segmentTarget.targetId)
  assert.equal(calls.length, 1)

  fb.reset(true)
  assert.equal(calls[0].signal.aborted, true)
  resolveSubmit({
    feedbackId: '55555555-5555-4555-8555-555555555555',
    targetType: segmentTarget.targetType,
    targetId: segmentTarget.targetId,
    content: '并发测试',
    status: 'pending',
    submittedAt: '2027-01-01T08:00:00Z',
  })
  assert.equal(await firstPromise, false)
  assert.equal(fb.isTargetPending('subtitle_segment', segmentTarget.targetId), false)
  assert.equal(fb.notice.value, null)
})

test('PR #136 评审回归：弹窗打开态不允许切换目标或清空已填内容', () => {
  const { fb } = createHarness()
  fb.open(segmentTarget)
  fb.content.value = '正在填写的问题说明'
  fb.open(chapterTarget)
  assert.equal(fb.activeTarget.value?.targetId, segmentTarget.targetId)
  assert.equal(fb.content.value, '正在填写的问题说明')
})

test('PR #136 评审回归：已提交目标可重新打开，由后端裁决 409 或 201（助教处理后）', async () => {
  const { fb, calls, setHandler } = createHarness()
  fb.open(segmentTarget)
  fb.content.value = '首次提交'
  assert.equal(await fb.submit(), true)
  assert.equal(fb.isTargetPending('subtitle_segment', segmentTarget.targetId), true)

  // 助教未处理前再次提交 → 后端返回 409
  setHandler(async () => { throw new ApiError(409, 'FEEDBACK_ALREADY_PENDING') })
  fb.open(segmentTarget)
  assert.equal(fb.activeTarget.value?.targetId, segmentTarget.targetId)
  fb.content.value = '助教处理前再次提交'
  assert.equal(await fb.submit(), false)
  assert.match(fb.error.value, /已有未处理的反馈/)
  fb.close()

  // 助教已处理后无需刷新页面再次打开提交 → 后端返回 201
  setHandler(async (cId, input, signal) => {
    calls.push({ courseId: cId, input, signal })
    return {
      feedbackId: '66666666-6666-4666-8666-666666666666',
      targetType: input.targetType,
      targetId: input.targetId,
      content: input.content,
      status: 'pending',
      submittedAt: '2027-01-01T09:50:00Z',
    }
  })
  fb.open(segmentTarget)
  fb.content.value = '助教处理后的二次提交'
  assert.equal(await fb.submit(), true)
  assert.equal(fb.activeTarget.value, null)
  assert.equal(fb.notice.value?.tone, 'success')
  assert.equal(calls.length, 2)
})
