import assert from 'node:assert/strict'
import test from 'node:test'

import { ApiError, getCourseDetail, listPublishedVideos, publishedVideoPlaybackUrl } from '../src/api.ts'

const courseId = '22222222-2222-4222-8222-222222222222'
const videoId = '11111111-1111-4111-8111-111111111111'
const course = { id: courseId, title: '计算机网络', role: 'student' }
const video = { video_id: videoId, title: '第一讲', video_status: 'published', duration_seconds: null }

test('在独立的课程详情路由重新校验当前账号角色', async (t) => {
  const signal = new AbortController().signal
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url, `/api/courses/${courseId}`)
    assert.deepEqual(options, { cache: 'no-store', signal })
    return Response.json(course)
  })
  assert.deepEqual(await getCourseDetail(courseId, signal), { ...course, createdAt: '', updatedAt: '' })
})

test('课程详情和发布视频列表保留服务端的权限错误', async (t) => {
  t.mock.method(globalThis, 'fetch', async () =>
    Response.json({ detail: { code: 'FORBIDDEN' } }, { status: 403 }),
  )
  for (const read of [getCourseDetail, listPublishedVideos]) {
    await assert.rejects(read(courseId), error =>
      error instanceof ApiError && error.status === 403 && error.code === 'FORBIDDEN',
    )
  }
})

test('学生端加载独立的已发布视频列表并接受未知时长', async (t) => {
  const signal = new AbortController().signal
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url, `/api/courses/${courseId}/published-videos`)
    assert.deepEqual(options, { cache: 'no-store', signal })
    return Response.json({ items: [video] })
  })
  assert.deepEqual(await listPublishedVideos(courseId, signal), [{ id: videoId, title: '第一讲', durationSeconds: null }])
})

test('误返回未发布记录、负时长或无效视频 ID 时拒绝渲染列表', async (t) => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json({ items: [] }))
  assert.deepEqual(await listPublishedVideos(courseId), [])
  for (const invalid of [
    { ...video, video_status: 'draft' },
    { ...video, video_status: 'pending_review' },
    { ...video, duration_seconds: -1 },
    { ...video, video_id: '..' },
  ]) {
    fetch.mock.mockImplementation(async () => Response.json({ items: [invalid] }))
    await assert.rejects(listPublishedVideos(courseId), /无法识别已发布视频响应/)
  }
})

test('受控媒体 URL 由同源路径和两个 UUID 构成', () => {
  assert.equal(publishedVideoPlaybackUrl(courseId, videoId), `/api/courses/${courseId}/videos/${videoId}/playback`)
  assert.throws(() => publishedVideoPlaybackUrl(courseId, '..'), { status: 422 })
  assert.throws(() => publishedVideoPlaybackUrl('../other', videoId), { status: 422 })
})

test('无效课程 ID 不发出网络请求', async (t) => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json({}))
  await assert.rejects(getCourseDetail('..'), { status: 422 })
  await assert.rejects(listPublishedVideos('https://example.test'), { status: 422 })
  assert.equal(fetch.mock.callCount(), 0)
})
