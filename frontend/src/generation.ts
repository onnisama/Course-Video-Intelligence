import type { ProcessingAuthorization, VideoStatus, videoTransport } from './api'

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

export function permitsGeneration(record: ProcessingAuthorization | null, now: number): boolean {
  return !!record && !record.revoked_at && record.purpose === 'subtitle_and_chapter_generation' &&
    record.services.includes('asr') && record.services.includes('llm') &&
    record.data_categories.includes('audio') && record.data_categories.includes('subtitle_text') &&
    record.recipients?.asr === 'bailian' && record.recipients?.llm === 'tongji' &&
    (record.valid_until === null || Date.parse(record.valid_until) > now)
}

export function canStart(status: GenerationStatus | null): boolean {
  return status?.video_status === 'draft' &&
    (status.generation === null || status.generation?.progress === 'failed')
}

export function acceptsAttempt(previous: GenerationStatus['generation'], next: GenerationStatus['generation']): boolean {
  if (next && (!next.task_id || !Number.isSafeInteger(next.attempt_no) || next.attempt_no < 1 ||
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
