import { computed, ref } from 'vue'

import { ApiError, submitCourseFeedback, type FeedbackTargetType } from './api.ts'

export const STUDENT_FEEDBACK_MAX_LENGTH = 200

export interface StudentFeedbackTarget {
  targetType: FeedbackTargetType
  targetId: string
  videoId: string
  title: string
  excerpt: string
}

export interface StudentFeedbackNotice {
  targetType: FeedbackTargetType
  targetId: string
  tone: 'success' | 'warning'
  message: string
}

export interface StudentFeedbackOptions {
  courseId: () => string
  isCurrentSession: () => boolean
  submitFeedback?: typeof submitCourseFeedback
  onDenied: (status: 401 | 403) => void
  onUnavailable: (videoId: string, targetType: FeedbackTargetType) => void
  onTargetNotFound?: (target: StudentFeedbackTarget) => void
}

export type FeedbackValidationResult =
  | { valid: true; cleaned: string; length: number }
  | { valid: false; reason: string; length: number }

export function countFeedbackChars(text: string): number {
  return [...text.trim()].length
}

export function validateFeedbackContent(raw: string): FeedbackValidationResult {
  const cleaned = raw.trim()
  const length = [...cleaned].length
  if (raw.includes('\0')) {
    return { valid: false, reason: '反馈说明不能包含空字符', length }
  }
  if (!cleaned) {
    return { valid: false, reason: '请输入反馈说明', length: 0 }
  }
  if (length > STUDENT_FEEDBACK_MAX_LENGTH) {
    return { valid: false, reason: `反馈说明不能超过 ${STUDENT_FEEDBACK_MAX_LENGTH} 字`, length }
  }
  return { valid: true, cleaned, length }
}

export function feedbackTargetKey(targetType: FeedbackTargetType, targetId: string): string {
  return `${targetType}:${targetId.toLowerCase()}`
}

export function useStudentFeedback(options: StudentFeedbackOptions) {
  const activeTarget = ref<StudentFeedbackTarget | null>(null)
  const content = ref('')
  const submitting = ref(false)
  const error = ref('')
  const notice = ref<StudentFeedbackNotice | null>(null)
  const pendingKeys = ref<Set<string>>(new Set())

  const trimmedLength = computed(() => countFeedbackChars(content.value))
  let epoch = 0
  let controller: AbortController | undefined

  function markPending(targetType: FeedbackTargetType, targetId: string): void {
    const key = feedbackTargetKey(targetType, targetId)
    if (pendingKeys.value.has(key)) return
    const next = new Set(pendingKeys.value)
    next.add(key)
    pendingKeys.value = next
  }

  function isTargetPending(targetType: FeedbackTargetType, targetId: string): boolean {
    return pendingKeys.value.has(feedbackTargetKey(targetType, targetId))
  }

  function open(target: StudentFeedbackTarget): void {
    if (submitting.value || activeTarget.value !== null) return
    activeTarget.value = target
    content.value = ''
    error.value = ''
  }

  function close(): void {
    if (submitting.value) return
    activeTarget.value = null
    content.value = ''
    error.value = ''
  }

  function dismissNotice(): void {
    notice.value = null
  }

  function reset(clearPending = true): void {
    epoch += 1
    controller?.abort()
    controller = undefined
    submitting.value = false
    activeTarget.value = null
    content.value = ''
    error.value = ''
    notice.value = null
    if (clearPending) {
      pendingKeys.value = new Set()
    }
  }

  async function submit(): Promise<boolean> {
    const target = activeTarget.value
    if (!target || submitting.value) return false

    const validation = validateFeedbackContent(content.value)
    if (!validation.valid) {
      error.value = validation.reason
      return false
    }

    if (!options.isCurrentSession()) {
      reset(true)
      options.onDenied(401)
      return false
    }

    const myEpoch = ++epoch
    controller?.abort()
    controller = new AbortController()
    const { signal } = controller
    submitting.value = true
    error.value = ''

    const send = options.submitFeedback ?? submitCourseFeedback
    try {
      await send(
        options.courseId(),
        {
          targetType: target.targetType,
          targetId: target.targetId,
          content: validation.cleaned,
        },
        signal,
      )
      if (signal.aborted || myEpoch !== epoch) return false
      if (!options.isCurrentSession()) {
        reset(true)
        options.onDenied(401)
        return false
      }
      markPending(target.targetType, target.targetId)
      activeTarget.value = null
      content.value = ''
      error.value = ''
      notice.value = {
        targetType: target.targetType,
        targetId: target.targetId,
        tone: 'success',
        message: '反馈已提交，教师或助教处理前请勿重复提交。',
      }
      return true
    } catch (failure) {
      if (signal.aborted || myEpoch !== epoch) return false
      if (!options.isCurrentSession()) {
        reset(true)
        options.onDenied(401)
        return false
      }
      if (failure instanceof ApiError) {
        if (failure.status === 401) {
          reset(true)
          options.onDenied(401)
          return false
        }
        if (failure.status === 403) {
          if (failure.code === 'ORIGIN_FORBIDDEN') {
            error.value = '请求来源校验失败，请刷新页面后重试'
            return false
          }
          reset(true)
          options.onDenied(403)
          return false
        }
        if (failure.status === 409) {
          if (failure.code === 'FEEDBACK_ALREADY_PENDING') {
            markPending(target.targetType, target.targetId)
            error.value = '你对该内容已有未处理的反馈，请等待教师或助教处理后再提交'
            return false
          }
          if (failure.code === 'CONTENT_NOT_PUBLISHED') {
            activeTarget.value = null
            content.value = ''
            error.value = ''
            notice.value = {
              targetType: target.targetType,
              targetId: target.targetId,
              tone: 'warning',
              message: '该视频或内容暂不可用，无法提交反馈。',
            }
            options.onUnavailable(target.videoId, target.targetType)
            return false
          }
        }
        if (failure.status === 404) {
          error.value = '目标内容暂不可用，请刷新后再试'
          options.onTargetNotFound?.(target)
          return false
        }
        if (failure.status === 422) {
          error.value = `反馈说明须为 1 到 ${STUDENT_FEEDBACK_MAX_LENGTH} 字，且不能包含无效字符`
          return false
        }
      }
      error.value = '提交反馈失败，服务暂不可用，请稍后重试'
      return false
    } finally {
      if (myEpoch === epoch) {
        submitting.value = false
        controller = undefined
      }
    }
  }

  return {
    activeTarget,
    content,
    submitting,
    error,
    notice,
    pendingKeys,
    trimmedLength,
    isTargetPending,
    open,
    close,
    dismissNotice,
    reset,
    submit,
  }
}
