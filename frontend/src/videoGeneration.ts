import { computed, reactive, ref } from 'vue'

import {
  ApiError, confirmProcessingAuthorization, getProcessingAuthorization, revokeProcessingAuthorization, videoTransport,
  type CourseVideo, type ProcessingAuthorization, type ProcessingAuthorizationInput,
} from './api.ts'
import {
  acceptsAttempt, authorizationInput, authorizationProblem, canStart, generationApi, permitsGeneration,
  recipientProblem, type GenerationStatus,
} from './generation.ts'

// 同一课程的可见行共享并发限制。离开视口的排队任务在执行前再次检查可见性。
export function createGenerationQueue(limit = 4) {
  const pending = new Set<() => Promise<void>>()
  let running = 0
  function run() {
    for (const job of pending) {
      if (running >= limit) break
      pending.delete(job)
      running++
      void job().finally(() => { running--; run() })
    }
  }
  return (job: () => Promise<void>) => {
    pending.add(job)
    run()
  }
}

interface Options {
  enqueue: ReturnType<typeof createGenerationQueue>
  sessionExpired: () => void
  accessDenied: () => void
}

export function createVideoGeneration(video: Pick<CourseVideo, 'id' | 'courseId'>, options: Options) {
  const api = generationApi(videoTransport(video))
  const status = ref<GenerationStatus | null>(null)
  const publication = ref<GenerationStatus['video_status']>()
  const scope = ref<ProcessingAuthorization | null>(null)
  const scopeLoaded = ref(false)
  // 只有写入结果未知时才必须等授权回读。普通查询失败会在下一次刷新时重置。
  const unconfirmedWrite = ref('')
  const authorizationError = ref('')
  const failure = ref('')
  const conflict = ref('')
  const checked = ref('')
  const reading = ref(false)
  const submitting = ref(false)
  const authorizing = ref(false)
  const now = ref(Date.now())
  const attempt = computed(() => status.value?.generation)
  const progress = computed(() => {
    if (!status.value) return failure.value ? '状态未知' : '查询中'
    if (!attempt.value) return '尚未生成'
    return { processing: '处理中', failed: '生成失败', succeeded: '已就绪' }[attempt.value.progress]
  })
  const reason = computed(() => attempt.value?.progress === 'failed'
    ? attempt.value.failure_reason?.trim() || '本次处理未完成。' : '')
  const rejection = ref('')
  const problem = computed(() => rejection.value || (scopeLoaded.value ? authorizationProblem(scope.value, now.value) : ''))
  const expired = computed(() => !!scope.value?.valid_until && !(Date.parse(scope.value.valid_until) > now.value))
  const error = computed(() => failure.value || unconfirmedWrite.value || conflict.value)
  const action = computed(() => submitting.value ? '正在提交…' : attempt.value ? '使用原视频重试' : '生成字幕与章节')
  const actionable = computed(() => canStart(status.value) && scopeLoaded.value && !error.value)
  const canManage = computed(() => !!status.value && scopeLoaded.value && !error.value &&
    attempt.value?.progress !== 'processing')
  const allowed = computed(() => actionable.value && !problem.value)
  const needsAuthorization = computed(() => actionable.value && !!problem.value)
  const busy = computed(() => reading.value || submitting.value || authorizing.value)
  // 只在后续查询失败时说明上一次写入结果，不能用它判断当前授权是否有效。
  let authorizationReceipt = ''
  let last: GenerationStatus['generation'] = null
  let request: AbortController | undefined
  let poll: ReturnType<typeof setTimeout> | undefined
  let expiry: ReturnType<typeof setTimeout> | undefined
  let visible = false
  let open = false
  let disposed = false

  function checkExpiry() {
    clearTimeout(expiry)
    now.value = Date.now()
    if (scope.value?.valid_until) {
      const remaining = Date.parse(scope.value.valid_until) - now.value
      if (remaining > 0) expiry = setTimeout(checkExpiry, Math.min(remaining, 2_147_483_647))
    }
  }

  function setScope(record: ProcessingAuthorization | null) {
    scope.value = record
    rejection.value = ''
    scopeLoaded.value = true
    unconfirmedWrite.value = ''
    checkExpiry()
  }

  function forgetScope() {
    setScope(null)
    scopeLoaded.value = false
  }

  function uncertain() {
    authorizationReceipt = ''
    forgetScope()
    unconfirmedWrite.value = '授权结果待核对，请重新查询。'
  }

  function schedule() {
    clearTimeout(poll)
    if (!disposed && (visible || open) && !busy.value && attempt.value?.progress === 'processing') {
      poll = setTimeout(() => options.enqueue(autoRefresh), 2500)
    }
  }

  async function autoRefresh() {
    if (disposed || (!visible && !open)) return
    await update('automatic')
  }

  function setVisible(value: boolean) {
    visible = value
    if (visible) options.enqueue(autoRefresh)
    else if (!open) clearTimeout(poll)
  }

  function setOpen(value: boolean) {
    open = value
    authorizationError.value = ''
    if (open) void update('open')
    else schedule()
  }

  function cancelRead() {
    if (!reading.value) return
    request?.abort()
    request = undefined
    reading.value = false
  }

  function invalidate() {
    if (disposed || submitting.value || authorizing.value) return
    cancelRead()
    conflict.value = ''
    status.value = null
    publication.value = undefined
    clearTimeout(poll)
    if (visible || open) options.enqueue(autoRefresh)
  }

  function setAuthorizing(value: boolean) {
    if (value) cancelRead()
    authorizing.value = value
    schedule()
  }

  async function read(signal: AbortSignal) {
    const result = await api.read(signal)
    signal.throwIfAborted()
    if (!result || !['draft', 'pending_review', 'published'].includes(result.video_status) ||
        !acceptsAttempt(last, result.generation) ||
        (result.generation?.failure_reason != null && typeof result.generation.failure_reason !== 'string')) {
      throw new Error('任务状态无效或过期')
    }
    last = result.generation
    status.value = result
    // 后续进度请求失败时保留最近一次确认的发布状态，不回退到列表初次加载时的草稿。
    publication.value = result.video_status
    checked.value = new Date().toLocaleTimeString('zh-CN')
  }

  // 列表和详情使用同一份任务快照。提交前复查用户看到的那一次任务和最新授权。
  async function update(mode: 'automatic' | 'open' | 'refresh' | 'authorize' | 'submit', expectedAuthorization?: string) {
    const start = mode === 'submit'
    if (disposed || busy.value || (start && !allowed.value)) return
    clearTimeout(poll)
    const current = new AbortController()
    request = current
    const { signal } = current
    const timeout = setTimeout(() => current.abort(), 15000)
    const previous = last
    reading.value = !start
    submitting.value = start
    failure.value = ''
    if (mode === 'refresh') conflict.value = ''
    let step: 'status' | 'scope' | 'submit' = 'status'
    let recheck = false
    try {
      await read(signal)
      signal.throwIfAborted()
      const attemptChanged = previous?.task_id !== attempt.value?.task_id ||
        previous?.attempt_no !== attempt.value?.attempt_no
      if (attemptChanged || previous?.progress !== attempt.value?.progress) {
        // 已查到新任务或新进度，即使后续授权查询失败，旧回执也不能再解释当前状态。
        authorizationReceipt = ''
        conflict.value = ''
      }
      if (start && (!canStart(status.value) || attemptChanged)) {
        authorizationReceipt = ''
        conflict.value = '任务已变化，本次未提交，请核对最新进度。'
        return
      }
      if (mode === 'authorize' && attempt.value?.progress === 'processing') {
        authorizationReceipt = ''
        conflict.value = '任务已变化，视频正在处理，未修改授权。'
        return
      }
      if (mode === 'authorize' || canStart(status.value) || (open && (mode !== 'automatic' || !scopeLoaded.value))) {
        step = 'scope'
        const record = await getProcessingAuthorization(video.courseId, video.id, signal)
        signal.throwIfAborted()
        if (record && (!Array.isArray(record.services) || !Array.isArray(record.data_categories))) {
          throw new Error('外发授权范围无效')
        }
        authorizationReceipt = ''
        setScope(record)
        if (start && problem.value) {
          rejection.value = record ? problem.value + '本次未提交。' : '外发授权已失效，本次未提交。'
          return
        }
        if (expectedAuthorization && record?.authorization_id !== expectedAuthorization) {
          conflict.value = '授权已变化，本次未提交，请重新核对。'
          return
        }
      } else if (!open) {
        // 列表只查进度，成功后清掉旧提示。详情内同一次处理的轮询保留刚撤销的回执。
        authorizationReceipt = ''
      }
      if (!start) return true
      step = 'submit'
      const accepted = await api.start(previous?.progress === 'failed', signal)
      signal.throwIfAborted()
      if (typeof accepted?.task_id !== 'string' || !accepted.task_id.trim() ||
          accepted.attempt_no !== (previous?.attempt_no ?? 0) + 1) throw new Error('受理结果待核对')
      last = { task_id: accepted.task_id, attempt_no: accepted.attempt_no, progress: 'processing', failure_reason: null }
      status.value = { video_status: 'draft', generation: last }
      checked.value = new Date().toLocaleTimeString('zh-CN')
    } catch (error) {
      if (disposed || request !== current) return
      if (step === 'status') status.value = null
      if (step !== 'submit') forgetScope()
      if (error instanceof ApiError && [401, 403, 404].includes(error.status)) authorizationReceipt = ''
      const notice = step === 'submit' && expectedAuthorization ? '新授权已保存。' : authorizationReceipt
      if (error instanceof ApiError) {
        if (error.status === 401) {
          status.value = null
          return options.sessionExpired()
        }
        if (error.status === 403 && error.code === 'ORIGIN_FORBIDDEN') {
          failure.value = '请求来源校验失败，请从系统入口重新打开页面。'
          return
        }
        if (error.status === 403) {
          status.value = null
          failure.value = '没有处理该视频的权限。'
          return options.accessDenied()
        }
        if (error.code?.startsWith('AUTHORIZATION_')) {
          setScope(null)
          if (error.code === 'AUTHORIZATION_EXPIRED') rejection.value = '外发授权已过期，请重新确认。'
          else if (error.code === 'AUTHORIZATION_MISSING') rejection.value = '未找到有效的外发授权，请重新确认。'
          else if (error.code === 'AUTHORIZATION_SCOPE_INSUFFICIENT') {
            rejection.value = '外发授权范围不足，请核对接收方和数据用途后重新确认。'
          } else rejection.value = '外发授权校验失败，请重新确认。'
          return
        }
        if (error.status === 404 || error.code === 'VIDEO_SERVICE_UNAVAILABLE') {
          failure.value = error.status === 404 ? '本课已找不到该视频。' : notice + '视频处理服务暂时不可用，请稍后重新查询。'
          return
        }
        if (step === 'submit' && error.status === 409) {
          conflict.value = notice + (error.code === 'TASK_NOT_RETRYABLE'
            ? '当前无法重试，请核对原视频和任务状态。'
            : '任务已变化，请核对最新进度。')
          recheck = true
          return
        }
      }
      if (step === 'scope') {
        failure.value = notice + '外发授权查询失败，请重新查询。'
      } else {
        failure.value = notice + (step === 'submit' ? '提交结果待核对，请先刷新进度。' : '进度查询失败，请重新查询。')
      }
    } finally {
      clearTimeout(timeout)
      if (!disposed && request === current) {
        request = undefined
        reading.value = submitting.value = false
        if (recheck) await update('automatic')
        else schedule()
      }
    }
  }

  // 单独保存和撤销只改变授权。生成操作必须由教师明确发起。
  async function writeAuthorization(input: ProcessingAuthorizationInput | null) {
    if (disposed || busy.value || !status.value || !scopeLoaded.value) return false
    if (input?.valid_until != null && !(Date.parse(input.valid_until) > Date.now())) {
      authorizationError.value = '请设置晚于当前时间的截止时间。'
      return false
    }
    setAuthorizing(true)
    authorizationReceipt = ''
    authorizationError.value = ''
    try {
      const signal = AbortSignal.timeout(15000)
      if (!input) {
        await revokeProcessingAuthorization(video.courseId, video.id, signal)
        if (disposed) return false
        setScope(null)
      } else {
        const record = await confirmProcessingAuthorization(video.courseId, video.id, input, signal)
        if (disposed) return false
        if (!record?.authorization_id || !Array.isArray(record.data_categories) || recipientProblem(record) ||
            record.purpose !== input.purpose || record.recipients?.llm !== input.recipients.llm ||
            (input.purpose === 'subtitle_and_chapter_generation' && !permitsGeneration(record, Date.now()))) {
          uncertain()
          return false
        }
        setScope(record)
      }
      authorizationReceipt = input ? '授权已保存。' : '授权已撤销。'
      return true
    } catch (error) {
      if (disposed) return false
      if (error instanceof ApiError) {
        if (error.status === 401) options.sessionExpired()
        else if (error.status === 403 && error.code === 'FORBIDDEN') {
          failure.value = '没有处理该视频的权限。'
          options.accessDenied()
        } else if (error.status === 422) authorizationError.value = '授权未保存，请核对授权范围和截止时间后再试。'
        else if (error.status === 403 || error.status === 404) {
          failure.value = '无法修改此视频的授权，请刷新课程并检查权限。'
        } else uncertain()
      } else uncertain()
      return false
    } finally {
      setAuthorizing(false)
    }
  }

  // 两个保存入口都要复查。覆盖授权会撤销原记录，可能中断另一页面刚启动的任务。
  async function saveAuthorization(full: boolean, validUntil: string | null, start = false) {
    if (disposed || busy.value || !canManage.value || (start && !needsAuthorization.value)) return false
    const target = last
    const originalStatus = status.value?.video_status
    const originalId = expired.value ? undefined : scope.value?.authorization_id
    if (!await update('authorize') || disposed || error.value) return false
    if (!canManage.value || (start && !needsAuthorization.value) ||
        originalStatus !== status.value?.video_status || target?.task_id !== last?.task_id ||
        target?.attempt_no !== last?.attempt_no || originalId !== scope.value?.authorization_id) {
      conflict.value = '任务或授权已变化，未修改授权，请核对后再操作。'
      return false
    }
    return writeAuthorization(authorizationInput(full, validUntil))
  }

  async function authorizeAndStart(validUntil: string | null) {
    if (!await saveAuthorization(true, validUntil, true)) return
    authorizationReceipt = last ? '授权已保存，本次重试尚未提交。' : '授权已保存，本次生成尚未提交。'
    await update('submit', scope.value?.authorization_id)
  }

  function dispose() {
    disposed = true
    clearTimeout(poll)
    clearTimeout(expiry)
    request?.abort()
  }

  return reactive({
    status, publication, scope, scopeLoaded, rejection, checked, reading, submitting, authorizing,
    progress, reason, problem, expired, allowed, needsAuthorization, busy, attempt, action, error, authorizeAndStart,
    refresh: () => update('refresh'), submit: () => update('submit'),
    authorizationError, canManage, saveAuthorization,
    clearAuthorizationError: () => { authorizationError.value = '' },
    revokeAuthorization: () => writeAuthorization(null),
    setVisible, setOpen, setScope, setAuthorizing, uncertain, invalidate, dispose,
  })
}

export type VideoGeneration = ReturnType<typeof createVideoGeneration>
