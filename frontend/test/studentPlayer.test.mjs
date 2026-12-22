import assert from 'node:assert/strict'
import test from 'node:test'

import { ApiError } from '../src/api.ts'
import {
  computeSeekStep,
  computeSeekTarget,
  formatVideoDuration,
  nextPlaylistIndex,
  useStudentCoursePlayer,
} from '../src/studentPlayer.ts'

const courseId = '11111111-1111-4111-8111-111111111111'
const videoA = { id: '22222222-2222-4222-8222-222222222221', title: '第一讲', durationSeconds: 75 }
const videoB = { id: '22222222-2222-4222-8222-222222222222', title: '第二讲', durationSeconds: null }
const studentCourse = { id: courseId, title: '数据结构', role: 'student', createdAt: '', updatedAt: '' }

test('时长缺失或非法时返回 null，不生成假时长', () => {
  assert.equal(formatVideoDuration(null), null)
  assert.equal(formatVideoDuration(-5), null)
  assert.equal(formatVideoDuration(Number.NaN), null)
  assert.equal(formatVideoDuration(Number.POSITIVE_INFINITY), null)
})

test('有效时长按分秒或时分秒格式化', () => {
  assert.equal(formatVideoDuration(0), '0:00')
  assert.equal(formatVideoDuration(9.8), '0:09')
  assert.equal(formatVideoDuration(75), '1:15')
  assert.equal(formatVideoDuration(3661), '1:01:01')
})

test('快进快退步长按总时长 1% 动态计算，且限制在 1s 到 5s 之间', () => {
  assert.equal(computeSeekStep(12), 1)
  assert.equal(computeSeekStep(100), 1)
  assert.equal(computeSeekStep(250), 2.5)
  assert.equal(computeSeekStep(500), 5)
  assert.equal(computeSeekStep(3600), 5)
  assert.equal(computeSeekStep(0), 1)
  assert.equal(computeSeekStep(Number.NaN), 1)
})

test('快进快退目标时间受 [0, duration] 边界钳制，无有效时长时返回 null', () => {
  assert.equal(computeSeekTarget(4, 12, 1), 5)
  assert.equal(computeSeekTarget(11.6, 12, 1), 12)
  assert.equal(computeSeekTarget(0.4, 12, -1), 0)
  assert.equal(computeSeekTarget(100, 300, 1), 103)
  assert.equal(computeSeekTarget(100, 3600, -1), 95)
  assert.equal(computeSeekTarget(2, Number.NaN, 1), null)
  assert.equal(computeSeekTarget(2, 0, 1), null)
})

test('片单键盘导航在边界处稳定停留且忽略无关按键', () => {
  assert.equal(nextPlaylistIndex(-1, 3, 'ArrowDown'), 0)
  assert.equal(nextPlaylistIndex(0, 3, 'ArrowDown'), 1)
  assert.equal(nextPlaylistIndex(2, 3, 'ArrowDown'), 2)
  assert.equal(nextPlaylistIndex(2, 3, 'ArrowUp'), 1)
  assert.equal(nextPlaylistIndex(0, 3, 'ArrowUp'), 0)
  assert.equal(nextPlaylistIndex(1, 3, 'Home'), 0)
  assert.equal(nextPlaylistIndex(1, 3, 'End'), 2)
  assert.equal(nextPlaylistIndex(1, 3, 'Enter'), null)
  assert.equal(nextPlaylistIndex(0, 0, 'ArrowDown'), null)
})

test('加载课程后默认不自动选中视频，可手动切换并重置播放失败状态', async () => {
  const verifiedHistory = []
  const state = useStudentCoursePlayer({
    getCourseDetail: async () => studentCourse,
    listPublishedVideos: async () => [videoA, videoB],
    onVerified: value => verifiedHistory.push(value),
  })

  await state.loadCourse(courseId)
  assert.equal(state.view.value.kind, 'course')
  assert.deepEqual(verifiedHistory, [false, true])
  assert.equal(state.selectedVideo.value, null)
  assert.equal(state.selectedIndex.value, -1)

  assert.equal(state.selectVideo(videoA.id), true)
  assert.equal(state.selectedVideo.value?.id, videoA.id)
  assert.equal(state.selectedIndex.value, 0)
  // 重复选择正在正常播放的视频不触发重复重建
  const prevAttempt = state.playbackAttempt.value
  assert.equal(state.selectVideo(videoA.id), false)
  assert.equal(state.playbackAttempt.value, prevAttempt)

  // 播放失败后重新点击同一视频或切换视频都会清除失败态并递增尝试序号
  state.markPlaybackFailed()
  assert.equal(state.playbackFailed.value, true)
  assert.equal(state.selectVideo(videoA.id), true)
  assert.equal(state.playbackFailed.value, false)
  assert.equal(state.playbackAttempt.value, prevAttempt + 1)

  assert.equal(state.selectVideo(videoB.id), true)
  assert.equal(state.selectedVideo.value?.id, videoB.id)
  assert.equal(state.selectedIndex.value, 1)
  assert.equal(state.selectVideo('missing-id'), false)
})

test('403 权限撤销时进入不可访问状态并清理已选视频', async () => {
  const verifiedHistory = []
  let revoked = false
  const state = useStudentCoursePlayer({
    getCourseDetail: async () => {
      if (revoked) throw new ApiError(403, 'FORBIDDEN')
      return studentCourse
    },
    listPublishedVideos: async () => [videoA],
    onVerified: value => verifiedHistory.push(value),
  })

  await state.loadCourse(courseId)
  state.selectVideo(videoA.id)
  assert.equal(state.selectedVideo.value?.id, videoA.id)

  revoked = true
  await state.loadCourse(courseId)
  assert.equal(state.view.value.kind, 'unavailable')
  assert.equal(state.selectedVideo.value, null)
  assert.equal(verifiedHistory.at(-1), false)
})

test('教师或助教角色进入学生播放页时拒绝访问且不请求已发布列表', async () => {
  for (const role of ['teacher', 'ta']) {
    const verifiedHistory = []
    let listCalls = 0
    const state = useStudentCoursePlayer({
      getCourseDetail: async () => ({ ...studentCourse, role }),
      listPublishedVideos: async () => {
        listCalls++
        return [videoA]
      },
      onVerified: value => verifiedHistory.push(value),
    })

    await state.loadCourse(courseId)
    assert.equal(state.view.value.kind, 'unavailable')
    assert.equal(state.selectedVideo.value, null)
    assert.equal(listCalls, 0)
    assert.deepEqual(verifiedHistory, [false])
  }
})

test('401 会话失效时通知上层退出登录态', async () => {
  let expired = 0
  const state = useStudentCoursePlayer({
    getCourseDetail: async () => {
      throw new ApiError(401, 'AUTH_REQUIRED')
    },
    listPublishedVideos: async () => [],
    onSessionExpired: () => { expired++ },
  })

  await state.loadCourse(courseId)
  assert.equal(expired, 1)
})

test('视频列表失败时保留已加载课程信息供局部重试', async () => {
  const state = useStudentCoursePlayer({
    getCourseDetail: async () => studentCourse,
    listPublishedVideos: async () => {
      throw new ApiError(503, 'VIDEO_UNAVAILABLE')
    },
  })

  await state.loadCourse(courseId)
  assert.equal(state.view.value.kind, 'course')
  assert.equal(state.view.value.course.title, '数据结构')
  assert.equal(state.view.value.videos, null)
  assert.equal(state.view.value.videoError, true)
})

test('并发重试时中止旧请求且忽略迟到的旧响应', async () => {
  const firstDetail = Promise.withResolvers()
  const secondDetail = Promise.withResolvers()
  const signals = []
  let calls = 0

  const state = useStudentCoursePlayer({
    getCourseDetail: async (_id, signal) => {
      signals.push(signal)
      calls++
      return calls === 1 ? firstDetail.promise : secondDetail.promise
    },
    listPublishedVideos: async () => [videoB],
  })

  const firstLoad = state.loadCourse(courseId)
  const secondLoad = state.loadCourse(courseId)
  assert.equal(signals[0].aborted, true)
  assert.equal(signals[1].aborted, false)

  secondDetail.resolve({ ...studentCourse, title: '最新课程' })
  await secondLoad
  firstDetail.resolve({ ...studentCourse, title: '过期课程' })
  await firstLoad

  assert.equal(state.view.value.kind, 'course')
  assert.equal(state.view.value.course.title, '最新课程')
  assert.deepEqual(state.videos.value, [videoB])
})

test('组件卸载 dispose 后中止在途请求且不覆盖状态', async () => {
  const pending = Promise.withResolvers()
  let capturedSignal
  const state = useStudentCoursePlayer({
    getCourseDetail: async (_id, signal) => {
      capturedSignal = signal
      return pending.promise
    },
    listPublishedVideos: async () => [videoA],
  })

  const loadPromise = state.loadCourse(courseId)
  state.dispose()
  assert.equal(capturedSignal.aborted, true)
  pending.resolve(studentCourse)
  await loadPromise
  assert.equal(state.view.value.kind, 'loading')
})
