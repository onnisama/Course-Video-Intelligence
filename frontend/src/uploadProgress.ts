export type UploadPhase = 'idle' | 'hashing' | 'uploading' | 'processing'

export interface UploadProgressEvent {
  phase: 'hashing' | 'uploading'
  loaded: number
  total: number
}

export interface UploadTelemetry {
  phase: UploadPhase
  percent: number
  loadedBytes: number
  totalBytes: number
  bytesPerSecond: number
  etaSeconds: number | null
  elapsedMs: number
}

const EMA_ALPHA = 0.35

export function formatFileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let value = bytes
  let unitIndex = 0
  while (value >= 1024 && unitIndex < units.length - 1) {
    value /= 1024
    unitIndex += 1
  }
  if (unitIndex === 0) return `${Math.round(value)} B`
  const digits = value >= 100 ? 0 : value >= 10 ? 1 : 2
  return `${value.toFixed(digits)} ${units[unitIndex]}`
}

export function formatTransferSpeed(bytesPerSecond: number): string {
  if (!Number.isFinite(bytesPerSecond) || bytesPerSecond <= 0) return '计算中…'
  return `${formatFileSize(bytesPerSecond)}/s`
}

export function formatEta(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds) || seconds < 0) return '计算中…'
  if (seconds < 1) return '即将完成'
  const rounded = Math.ceil(seconds)
  if (rounded < 60) return `约 ${rounded} 秒`
  const minutes = Math.floor(rounded / 60)
  const remainder = rounded % 60
  return remainder > 0 ? `约 ${minutes} 分 ${remainder} 秒` : `约 ${minutes} 分钟`
}

function clampLoaded(loaded: number, total: number): number {
  if (!Number.isFinite(loaded) || loaded <= 0) return 0
  if (Number.isFinite(total) && total > 0) return Math.min(total, loaded)
  return loaded
}

function calcPercent(loaded: number, total: number): number {
  if (!Number.isFinite(total) || total <= 0) return 0
  return Math.max(0, Math.min(100, Math.round((loaded / total) * 100)))
}

export function createUploadProgressTracker(
  initialTotalBytes: number,
  nowFn: () => number = () => Date.now(),
) {
  let startedAt = nowFn()
  let lastSampleAt = startedAt
  let lastLoadedBytes = 0
  let totalBytes = Number.isFinite(initialTotalBytes) && initialTotalBytes > 0 ? initialTotalBytes : 0
  let state: UploadTelemetry = {
    phase: 'idle',
    percent: 0,
    loadedBytes: 0,
    totalBytes,
    bytesPerSecond: 0,
    etaSeconds: null,
    elapsedMs: 0,
  }

  function clone(): UploadTelemetry {
    return { ...state }
  }

  function updateTotal(nextTotal: number): number {
    if (Number.isFinite(nextTotal) && nextTotal > 0) totalBytes = nextTotal
    return totalBytes
  }

  return {
    onHashProgress(loaded: number, total: number): UploadTelemetry {
      const resolvedTotal = updateTotal(total)
      const safeLoaded = clampLoaded(loaded, resolvedTotal)
      const now = nowFn()
      if (state.phase !== 'hashing') {
        startedAt = now
        lastSampleAt = now
        lastLoadedBytes = 0
      }
      state = {
        phase: 'hashing',
        percent: calcPercent(safeLoaded, resolvedTotal),
        loadedBytes: safeLoaded,
        totalBytes: resolvedTotal,
        bytesPerSecond: 0,
        etaSeconds: null,
        elapsedMs: Math.max(0, now - startedAt),
      }
      return clone()
    },

    onUploadProgress(loaded: number, total: number): UploadTelemetry {
      const resolvedTotal = updateTotal(total)
      const safeLoaded = clampLoaded(loaded, resolvedTotal)
      const now = nowFn()
      if (state.phase !== 'uploading' && state.phase !== 'processing') {
        startedAt = now
        lastSampleAt = now
        lastLoadedBytes = 0
        state.bytesPerSecond = 0
      }

      let bytesPerSecond = state.bytesPerSecond
      const dtSeconds = (now - lastSampleAt) / 1000
      const deltaBytes = safeLoaded - lastLoadedBytes
      if (dtSeconds > 0 && deltaBytes > 0) {
        const instantSpeed = deltaBytes / dtSeconds
        bytesPerSecond = bytesPerSecond > 0
          ? EMA_ALPHA * instantSpeed + (1 - EMA_ALPHA) * bytesPerSecond
          : instantSpeed
        lastSampleAt = now
        lastLoadedBytes = safeLoaded
      } else if (safeLoaded < lastLoadedBytes) {
        lastSampleAt = now
        lastLoadedBytes = safeLoaded
      }

      const percent = calcPercent(safeLoaded, resolvedTotal)
      const finishedTransfer = resolvedTotal > 0 && safeLoaded >= resolvedTotal
      const remaining = Math.max(0, resolvedTotal - safeLoaded)
      const etaSeconds = finishedTransfer
        ? 0
        : bytesPerSecond > 0 && resolvedTotal > 0
          ? remaining / bytesPerSecond
          : null

      state = {
        phase: finishedTransfer ? 'processing' : 'uploading',
        percent: finishedTransfer ? 100 : percent,
        loadedBytes: safeLoaded,
        totalBytes: resolvedTotal,
        bytesPerSecond,
        etaSeconds,
        elapsedMs: Math.max(0, now - startedAt),
      }
      return clone()
    },

    markProcessing(): UploadTelemetry {
      const now = nowFn()
      state = {
        phase: 'processing',
        percent: 100,
        loadedBytes: totalBytes,
        totalBytes,
        bytesPerSecond: state.bytesPerSecond,
        etaSeconds: 0,
        elapsedMs: Math.max(0, now - startedAt),
      }
      return clone()
    },

    reset(nextTotalBytes = 0): UploadTelemetry {
      startedAt = nowFn()
      lastSampleAt = startedAt
      lastLoadedBytes = 0
      totalBytes = Number.isFinite(nextTotalBytes) && nextTotalBytes > 0 ? nextTotalBytes : 0
      state = {
        phase: 'idle',
        percent: 0,
        loadedBytes: 0,
        totalBytes,
        bytesPerSecond: 0,
        etaSeconds: null,
        elapsedMs: 0,
      }
      return clone()
    },

    snapshot(): UploadTelemetry {
      return clone()
    },
  }
}
