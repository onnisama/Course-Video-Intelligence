import assert from 'node:assert/strict'
import test from 'node:test'

import { ApiError, uploadCourseVideo } from '../src/api.ts'
import {
  createUploadProgressTracker,
  formatEta,
  formatFileSize,
  formatTransferSpeed,
} from '../src/uploadProgress.ts'
import { createVideoUploader } from '../src/videoUpload.ts'

test('文件体积、传输速率与剩余时间格式化正确', () => {
  assert.equal(formatFileSize(0), '0 B')
  assert.equal(formatFileSize(-12), '0 B')
  assert.equal(formatFileSize(512), '512 B')
  assert.equal(formatFileSize(1024), '1.00 KB')
  assert.equal(formatFileSize(15.4 * 1024 * 1024), '15.4 MB')
  assert.equal(formatFileSize(1.5 * 1024 * 1024 * 1024), '1.50 GB')

  assert.equal(formatTransferSpeed(0), '计算中…')
  assert.equal(formatTransferSpeed(2 * 1024 * 1024), '2.00 MB/s')

  assert.equal(formatEta(null), '计算中…')
  assert.equal(formatEta(0.4), '即将完成')
  assert.equal(formatEta(12.2), '约 13 秒')
  assert.equal(formatEta(120), '约 2 分钟')
  assert.equal(formatEta(125), '约 2 分 5 秒')
})

test('上传进度跟踪器平滑速率并在 100% 时自动切入服务端校验阶段', () => {
  let now = 1000
  const tracker = createUploadProgressTracker(10 * 1024 * 1024, () => now)

  const hashStart = tracker.onHashProgress(0, 10 * 1024 * 1024)
  assert.equal(hashStart.phase, 'hashing')
  assert.equal(hashStart.percent, 0)

  now = 1500
  const hashDone = tracker.onHashProgress(10 * 1024 * 1024, 10 * 1024 * 1024)
  assert.equal(hashDone.phase, 'hashing')
  assert.equal(hashDone.percent, 100)

  now = 2000
  const up1 = tracker.onUploadProgress(0, 10 * 1024 * 1024)
  assert.equal(up1.phase, 'uploading')
  assert.equal(up1.percent, 0)
  assert.equal(up1.etaSeconds, null)

  now = 3000
  const up2 = tracker.onUploadProgress(2 * 1024 * 1024, 10 * 1024 * 1024)
  assert.equal(up2.phase, 'uploading')
  assert.equal(up2.percent, 20)
  assert.equal(up2.bytesPerSecond, 2 * 1024 * 1024)
  assert.equal(up2.etaSeconds, 4)

  // EMA 平滑：瞬时速率变成 4 MB/s，平滑后为 0.35*4 + 0.65*2 = 2.7 MB/s
  now = 4000
  const up3 = tracker.onUploadProgress(6 * 1024 * 1024, 10 * 1024 * 1024)
  assert.equal(up3.phase, 'uploading')
  assert.equal(up3.percent, 60)
  assert.ok(Math.abs(up3.bytesPerSecond - 2.7 * 1024 * 1024) < 1)
  assert.ok(up3.etaSeconds !== null && up3.etaSeconds > 1 && up3.etaSeconds < 2)

  // 字节传满后自动转为 processing，消除“100% 假死”错觉
  now = 5000
  const done = tracker.onUploadProgress(10 * 1024 * 1024, 10 * 1024 * 1024)
  assert.equal(done.phase, 'processing')
  assert.equal(done.percent, 100)
  assert.equal(done.etaSeconds, 0)
})

function installMockXHR(behavior) {
  const original = globalThis.XMLHttpRequest
  class MockXMLHttpRequest {
    constructor() {
      this.headers = {}
      this.upload = {}
      this.status = 0
      this.responseText = ''
      this.aborted = false
    }
    open(method, url) {
      this.method = method
      this.url = url
    }
    setRequestHeader(key, value) {
      this.headers[key] = value
    }
    abort() {
      this.aborted = true
      this.onabort?.()
    }
    send(body) {
      behavior(this, body)
    }
  }
  globalThis.XMLHttpRequest = MockXMLHttpRequest
  return () => {
    if (original === undefined) delete globalThis.XMLHttpRequest
    else globalThis.XMLHttpRequest = original
  }
}

test('uploadCourseVideo 在提供 onProgress 时经 XHR 上报字节进度并解析错误', async () => {
  const courseId = '22222222-2222-4222-8222-222222222222'
  const file = new File(['abcdefghij'], 'demo.mp4', { type: 'video/mp4' })
  const events = []
  const draft = {
    video_id: '11111111-1111-4111-8111-111111111111',
    course_id: courseId,
    title: '演示视频',
    original_filename: 'demo.mp4',
    uploaded_at: '2026-12-11T06:00:00Z',
    video_status: 'draft',
  }

  let restore = installMockXHR((xhr) => {
    assert.equal(xhr.method, 'POST')
    assert.equal(xhr.url, `/api/courses/${courseId}/videos`)
    assert.equal(xhr.headers['Idempotency-Key'], 'abc123')
    xhr.upload.onprogress({ lengthComputable: true, loaded: 4, total: 10 })
    xhr.upload.onprogress({ lengthComputable: true, loaded: 10, total: 10 })
    xhr.status = 201
    xhr.responseText = JSON.stringify(draft)
    xhr.onload()
  })
  try {
    const saved = await uploadCourseVideo(
      courseId, file, '演示视频', undefined, 'abc123',
      (loaded, total) => events.push([loaded, total]),
    )
    assert.equal(saved.id, draft.video_id)
    assert.deepEqual(events, [[4, 10], [10, 10]])
  } finally {
    restore()
  }

  restore = installMockXHR((xhr) => {
    xhr.status = 413
    xhr.responseText = 'Request Entity Too Large'
    xhr.onload()
  })
  try {
    await assert.rejects(
      uploadCourseVideo(courseId, file, '', undefined, undefined, () => {}),
      err => err instanceof ApiError && err.status === 413 && Object.keys(err.detail).length === 0,
    )
  } finally {
    restore()
  }

  restore = installMockXHR((xhr) => {
    xhr.status = 415
    xhr.responseText = JSON.stringify({ detail: { code: 'UNSUPPORTED_VIDEO_FORMAT' } })
    xhr.onload()
  })
  try {
    await assert.rejects(
      uploadCourseVideo(courseId, file, '', undefined, undefined, () => {}),
      err => err instanceof ApiError && err.status === 415 && err.code === 'UNSUPPORTED_VIDEO_FORMAT',
    )
  } finally {
    restore()
  }
})

test('uploadCourseVideo 取消信号会中止 XHR 并抛出 AbortError', async () => {
  const courseId = '22222222-2222-4222-8222-222222222222'
  const file = new File(['hello'], 'cancel.mp4', { type: 'video/mp4' })
  const controller = new AbortController()
  let seenXhr
  const restore = installMockXHR((xhr) => {
    seenXhr = xhr
    setTimeout(() => controller.abort(), 5)
  })
  try {
    await assert.rejects(
      uploadCourseVideo(courseId, file, '', controller.signal, undefined, () => {}),
      { name: 'AbortError' },
    )
    assert.equal(seenXhr?.aborted, true)
  } finally {
    restore()
  }
})

test('createVideoUploader 依次上报 hashing 与 uploading 进度', async () => {
  const phases = []
  const file = new File([new Uint8Array(1024)], 'lesson.mp4', { type: 'video/mp4' })
  const storage = {
    map: new Map(),
    getItem(k) { return this.map.get(k) ?? null },
    setItem(k, v) { this.map.set(k, v) },
    removeItem(k) { this.map.delete(k) },
  }
  const upload = createVideoUploader(async (_c, _f, _t, _s, _k, onProgress) => {
    onProgress?.(512, 1024)
    onProgress?.(1024, 1024)
    return { id: 'vid-1' }
  }, storage)

  const res = await upload('teacher', 'course-1', file, '', undefined, event => phases.push(event))
  assert.equal(res.id, 'vid-1')
  assert.ok(phases.some(e => e.phase === 'hashing' && e.loaded === 1024))
  assert.ok(phases.some(e => e.phase === 'uploading' && e.loaded === 512))
  assert.ok(phases.some(e => e.phase === 'uploading' && e.loaded === 1024))
})
