import assert from 'node:assert/strict'
import test from 'node:test'

import { ApiError, listUploadedVideos, prepareVideoUpload, uploadCourseVideo } from '../src/api.ts'

const courseId = '22222222-2222-4222-8222-222222222222'
const url = `/api/courses/${courseId}/videos`
const draft = {
  video_id: '11111111-1111-4111-8111-111111111111',
  course_id: courseId,
  title: '示例课程视频',
  original_filename: 'lecture.mp4',
  uploaded_at: '2026-12-11T06:00:00Z',
  video_status: 'draft',
}

test('课程视频列表使用所选课程的 ID 并读取展示字段', async (t) => {
  const controller = new AbortController()
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    assert.equal(path, url)
    assert.equal(options.signal, controller.signal)
    return Response.json({ items: [draft] })
  })

  assert.deepEqual(await listUploadedVideos(courseId, controller.signal), [{
    id: draft.video_id,
    courseId,
    title: draft.title,
    originalFilename: draft.original_filename,
    uploadedAt: draft.uploaded_at,
    status: 'draft',
  }])
})

test('上传使用 multipart 表单并保留浏览器生成的 Content-Type', async (t) => {
  const file = new File(['fixture'], 'lecture.mp4', { type: 'video/mp4' })
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    assert.equal(path, url)
    assert.equal(options.method, 'POST')
    assert.ok(options.body instanceof FormData)
    assert.equal(options.body.get('file').name, file.name)
    assert.equal(options.body.get('title'), '示例课程视频')
    assert.equal(new Headers(options.headers).has('content-type'), false)
    return Response.json(draft, { status: 201 })
  })

  assert.equal((await uploadCourseVideo(courseId, file, '  示例课程视频  ')).status, 'draft')
})

test('响应丢失后的同一次上传沿用幂等键', async (t) => {
  const file = new File(['fixture'], 'lecture.mp4', { type: 'video/mp4' })
  const original = prepareVideoUpload(file, '  示例课程视频  ')
  const keys = []
  t.mock.method(globalThis, 'fetch', async (_path, options) => {
    keys.push(new Headers(options.headers).get('Idempotency-Key'))
    if (keys.length === 1) throw new TypeError('fixture: response lost')
    return Response.json(draft, { status: 201 })
  })

  await assert.rejects(uploadCourseVideo(courseId, original.file, original.title, undefined, original.idempotencyKey))
  const retry = prepareVideoUpload(file, '示例课程视频', original)
  const saved = await uploadCourseVideo(courseId, retry.file, retry.title, undefined, retry.idempotencyKey)

  assert.equal(saved.id, draft.video_id)
  assert.match(original.idempotencyKey, /^[0-9a-f]{32}$/)
  assert.deepEqual(keys, [original.idempotencyKey, original.idempotencyKey])
  assert.notEqual(prepareVideoUpload(file, '新的标题', retry).idempotencyKey, original.idempotencyKey)
  const anotherFile = new File(['second fixture'], 'lecture.mp4', { type: 'video/mp4' })
  assert.notEqual(prepareVideoUpload(anotherFile, retry.title, retry).idempotencyKey, original.idempotencyKey)
})

test('空标题交由后端使用原文件名', async (t) => {
  const file = new File(['fixture'], 'lecture.mp4', { type: 'video/mp4' })
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    assert.equal(options.body.has('title'), false)
    return Response.json({ ...draft, title: file.name }, { status: 201 })
  })

  assert.equal((await uploadCourseVideo(courseId, file, '  ')).title, file.name)
})

for (const [status, detail] of [
  [413, { code: 'VIDEO_TOO_LARGE', max_size_bytes: 1024 }],
  [415, { code: 'UNSUPPORTED_VIDEO_FORMAT', supported_formats: ['MP4（H.264 视频、AAC 音频）'] }],
]) {
  test(`上传错误 ${status} 保留后端的限制说明`, async (t) => {
    t.mock.method(globalThis, 'fetch', async () => Response.json({ detail }, { status }))
    const file = new File(['fixture'], 'lecture.mp4', { type: 'video/mp4' })

    await assert.rejects(uploadCourseVideo(courseId, file, ''), (error) => {
      assert.ok(error instanceof ApiError)
      assert.equal(error.status, status)
      assert.equal(error.code, detail.code)
      assert.deepEqual(error.detail, detail)
      return true
    })
  })
}

test('网关的 JSON 413 保留实际配置的单文件上限', async (t) => {
  const detail = { code: 'VIDEO_TOO_LARGE', max_size_bytes: 1572864 }
  t.mock.method(globalThis, 'fetch', async () => Response.json({ detail }, {
    status: 413, headers: { Server: 'nginx' },
  }))
  const file = new File(['fixture'], 'lecture.mp4', { type: 'video/mp4' })

  await assert.rejects(uploadCourseVideo(courseId, file, ''), (error) => {
    assert.ok(error instanceof ApiError)
    assert.equal(error.status, 413)
    assert.deepEqual(error.detail, detail)
    return true
  })
})

test('网关返回非 JSON 的超限响应时仍保留 413', async (t) => {
  t.mock.method(globalThis, 'fetch', async () => new Response('Request Entity Too Large', { status: 413 }))
  const file = new File(['fixture'], 'lecture.mp4', { type: 'video/mp4' })

  await assert.rejects(uploadCourseVideo(courseId, file, ''), (error) => {
    assert.ok(error instanceof ApiError)
    assert.equal(error.status, 413)
    assert.deepEqual(error.detail, {})
    return true
  })
})
