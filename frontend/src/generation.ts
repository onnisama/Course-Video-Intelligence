import type { ProcessingAuthorization, ProcessingAuthorizationInput, VideoStatus, videoTransport } from './api'

export interface GenerationAttempt {
  task_id: string
  attempt_no: number
  progress: 'processing' | 'failed' | 'succeeded'
  failure_reason: string | null
  started_at: string
  finished_at: string | null
}

export interface GenerationStatus {
  generation: Omit<GenerationAttempt, 'started_at' | 'finished_at'> | null
  video_status: VideoStatus
}

const platforms = { asr: 'bailian', llm: 'tongji' } as const

export function authorizationInput(full: boolean, validUntil: string | null): ProcessingAuthorizationInput {
  return {
    services: full ? ['asr', 'llm'] : ['asr'],
    data_categories: full ? ['audio', 'subtitle_text'] : ['audio'],
    recipients: full ? { ...platforms } : { asr: platforms.asr },
    purpose: full ? 'subtitle_and_chapter_generation' : 'subtitle_generation',
    valid_until: validUntil,
  }
}

// 只认可授权记录中明确保存的平台，不用当前配置补全历史记录。
export function recipientProblem(record: ProcessingAuthorization): string {
  const { services, recipients } = record
  if (!recipients) return '原授权没有记录接收平台，请重新确认。'
  if (!Array.isArray(services) || !services.includes('asr') ||
      Object.keys(recipients).length !== services.length ||
      services.some(service => !Object.hasOwn(platforms, service) || recipients[service] !== platforms[service])) {
    return '本次接收平台与原授权不一致，请重新确认。'
  }
  return ''
}

export function authorizationProblem(record: ProcessingAuthorization | null, now: number): string {
  if (!record || record.revoked_at) return '当前无有效外发授权。'
  if (record.valid_until !== null && !(Date.parse(record.valid_until) > now)) return '外发授权已过期。'
  if (record.purpose !== 'subtitle_and_chapter_generation') return '当前授权用途未覆盖章节和摘要。'
  if (!Array.isArray(record.services) || !record.services.includes('asr') || !record.services.includes('llm')) {
    return '还需授权语音识别和字幕处理两项服务。'
  }
  if (!Array.isArray(record.data_categories) || !record.data_categories.includes('audio') ||
      !record.data_categories.includes('subtitle_text')) return '生成内容需要使用音频和字幕文本。'
  return recipientProblem(record)
}

export function permitsGeneration(record: ProcessingAuthorization | null, now: number): boolean {
  return !authorizationProblem(record, now)
}

export function canStart(status: GenerationStatus | null): boolean {
  return status?.video_status === 'draft' &&
    (status.generation === null || status.generation?.progress === 'failed')
}

export function acceptsAttempt(previous: GenerationStatus['generation'], next: GenerationStatus['generation']): boolean {
  if (next !== null && (!next || typeof next.task_id !== 'string' || !next.task_id.trim() ||
    !Number.isSafeInteger(next.attempt_no) || next.attempt_no < 1 ||
    !['processing', 'failed', 'succeeded'].includes(next.progress))) return false
  if (!previous) return true
  if (!next || next.attempt_no < previous.attempt_no) return false
  return next.attempt_no > previous.attempt_no ||
    (next.task_id === previous.task_id && (previous.progress === 'processing' || previous.progress === next.progress))
}

export function generationApi(transport: ReturnType<typeof videoTransport>) {
  return {
    read: (signal: AbortSignal) => transport.json<GenerationStatus>('generation', signal),
    start: (retry: boolean, signal: AbortSignal) =>
      transport.json<Pick<GenerationAttempt, 'task_id' | 'attempt_no'>>(
        retry ? 'generation/retry' : 'generation', signal, 'POST',
      ),
  }
}
