import assert from 'node:assert/strict'
import test from 'node:test'

import { ApiError } from '../src/api.ts'
import {
  computeScrollAdjustment,
  computeSeekStep,
  computeSeekTarget,
  formatPlaylistItemAriaLabel,
  formatVideoDuration,
  getPlaybackStatusDisplay,
  nextPlaylistIndex,
  resolveMediaPlaybackStatus,
  seekToPosition,
  useStudentCoursePlayer,
} from '../src/studentPlayer.ts'

function stagedMedia(fields = {}) {
  return Object.assign(new EventTarget(), {
    readyState: 1, duration: 600, currentTime: 33, autoplay: true, paused: false,
    pause() { this.paused = true },
  }, fields)
}

test('字幕与章节都等 seeked 后再完成定位，保持暂停并保留原始小数秒和零秒', async () => {
  const media = stagedMedia()
  for (const target of [118, 300, 462.125, 0]) {
    let settled = false
    const jump = seekToPosition(media, target, new AbortController().signal, () => {}).then(() => { settled = true })
    assert.equal(media.currentTime, target)
    assert.ok(media.paused && !media.autoplay)
    media.seeking = true
    media.dispatchEvent(new Event('seeked'))
    await Promise.resolve()
    assert.equal(settled, false)
    media.seeking = false
    media.dispatchEvent(new Event('seeked'))
    await jump
    assert.equal(settled, true)
  }
})

test('定位拒绝无效目标和不可用媒体时长，不暂停或改写原位置', async () => {
  for (const [time, duration] of [[-1, 20], [NaN, 20], [Infinity, 20], [20, 20], [21, 20], [0, NaN], [0, Infinity]]) {
    const media = stagedMedia({ duration, currentTime: 2 })
    await assert.rejects(seekToPosition(media, time, new AbortController().signal, () => {}), { status: 409 })
    assert.equal(media.currentTime, 2)
    assert.equal(media.paused, false)
  }
})

test('同一目标等元数据和实际跳转时都重新校验会话与可见性', async () => {
  for (const deniedAt of [1, 2]) {
    const media = stagedMedia({ readyState: 0 })
    let checks = 0
    const jump = seekToPosition(media, 0, new AbortController().signal, () => {
      if (++checks === deniedAt) throw new ApiError(403)
    })
    assert.equal(media.currentTime, 33)
    media.dispatchEvent(new Event('loadedmetadata'))
    await Promise.resolve()
    if (deniedAt === 1) assert.equal(media.currentTime, 33)
    else media.dispatchEvent(new Event('seeked'))
    await assert.rejects(jump, { status: 403 })
  }
})

test('面板切换或媒体加载失败时结束等待，迟到事件不会执行旧跳转', async () => {
  for (const readyState of [0, 1]) {
    for (const cancel of [true, false]) {
      const controller = new AbortController()
      const media = stagedMedia({ readyState })
      const jump = seekToPosition(media, 300, controller.signal, () => {})
      if (cancel) controller.abort()
      else media.dispatchEvent(new Event('error'))
      await assert.rejects(jump)
      media.currentTime = 118
      media.dispatchEvent(new Event('loadedmetadata'))
      media.dispatchEvent(new Event('seeked'))
      assert.equal(media.currentTime, 118)
    }
  }
})

test('实际落点误差允许正负一秒，超过阈值不能报告成功', async () => {
  for (const offset of [-1, 1, -1.1, 1.1, NaN]) {
    const media = stagedMedia()
    const jump = seekToPosition(media, 118, new AbortController().signal, () => {})
    media.currentTime = 118 + offset
    media.dispatchEvent(new Event('seeked'))
    if (Math.abs(offset) <= 1) await jump
    else await assert.rejects(jump, { status: 503 })
  }
})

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

test('视口与面板滚动偏移量在元素已可见时返回 0，越界时仅滚动到完整可见位置', () => {
  // 已处于可见区域内（如 1366x768 桌面端）：零跳动
  assert.equal(computeScrollAdjustment(690, 740, 768, 12), 0)
  // 平板 768x768 按 End 焦点落到视口下方：向下滚动最小距离
  assert.equal(computeScrollAdjustment(964, 1014, 768, 12), 258)
  // 页面滚到下方后按 Home 焦点落到视口上方：向上滚动最小距离
  assert.equal(computeScrollAdjustment(-42, 8, 768, 12), -54)
  // 元素高于容器时：顶部已靠近上沿时不抖动，越界时对齐顶部
  assert.equal(computeScrollAdjustment(6, 620, 400, 12), 0)
  assert.equal(computeScrollAdjustment(-30, 580, 400, 12), -30)
  assert.equal(computeScrollAdjustment(50, 660, 400, 12), 50)
  // 非法输入安全返回 0
  assert.equal(computeScrollAdjustment(Number.NaN, 100, 768, 12), 0)
  assert.equal(computeScrollAdjustment(10, 50, 0, 12), 0)
})

test('播放状态映射与读屏标签覆盖加载、播放、暂停、播完与失败', () => {
  assert.deepEqual(getPlaybackStatusDisplay('loading'), {
    stageLabel: '加载中',
    playlistLabel: '加载中',
    ariaPrefix: '正在加载',
  })
  assert.deepEqual(getPlaybackStatusDisplay('playing'), {
    stageLabel: '正在播放',
    playlistLabel: '播放中',
    ariaPrefix: '正在播放',
  })
  assert.deepEqual(getPlaybackStatusDisplay('paused'), {
    stageLabel: '已暂停',
    playlistLabel: '已暂停',
    ariaPrefix: '已暂停',
  })
  assert.deepEqual(getPlaybackStatusDisplay('ended'), {
    stageLabel: '已播完',
    playlistLabel: '已播完',
    ariaPrefix: '已播完',
  })
  assert.deepEqual(getPlaybackStatusDisplay('failed'), {
    stageLabel: '播放失败',
    playlistLabel: '播放失败',
    ariaPrefix: '播放失败',
    ariaSuffix: '，点击重试',
  })

  assert.equal(formatPlaylistItemAriaLabel('第一讲', false, 'playing'), '播放 第一讲')
  assert.equal(formatPlaylistItemAriaLabel('第一讲', true, 'playing'), '正在播放 第一讲')
  assert.equal(formatPlaylistItemAriaLabel('第一讲', true, 'paused'), '已暂停 第一讲')
  assert.equal(formatPlaylistItemAriaLabel('第一讲', true, 'ended'), '已播完 第一讲')
  assert.equal(formatPlaylistItemAriaLabel('第一讲', true, 'failed'), '播放失败 第一讲，点击重试')
})

test('媒体首帧未就绪前不提前报告正在播放', () => {
  // 延迟媒体响应期间：即使 paused 已为 false，readyState < 3 仍保持加载中
  assert.equal(resolveMediaPlaybackStatus({ paused: false, ended: false, readyState: 0 }), 'loading')
  assert.equal(resolveMediaPlaybackStatus({ paused: false, ended: false, readyState: 1 }), 'loading')
  assert.equal(resolveMediaPlaybackStatus({ paused: false, ended: false, readyState: 2 }), 'loading')
  // 数据就绪（HAVE_FUTURE_DATA / HAVE_ENOUGH_DATA）后才报告播放中
  assert.equal(resolveMediaPlaybackStatus({ paused: false, ended: false, readyState: 3 }), 'playing')
  assert.equal(resolveMediaPlaybackStatus({ paused: false, ended: false, readyState: 4 }), 'playing')
  // 暂停与播完优先于 readyState
  assert.equal(resolveMediaPlaybackStatus({ paused: true, ended: false, readyState: 0 }), 'paused')
  assert.equal(resolveMediaPlaybackStatus({ paused: true, ended: false, readyState: 4 }), 'paused')
  assert.equal(resolveMediaPlaybackStatus({ paused: true, ended: true, readyState: 4 }), 'ended')
  assert.equal(resolveMediaPlaybackStatus({ paused: false, ended: true, readyState: 4 }), 'ended')
})

test('播放状态机完整追踪播放/暂停/继续/播完/回拖/失败并忽略失效事件', async () => {
  const state = useStudentCoursePlayer({
    getCourseDetail: async () => studentCourse,
    listPublishedVideos: async () => [videoA, videoB],
  })

  await state.loadCourse(courseId)
  assert.equal(state.playbackStatus.value, 'idle')
  // 未选片时忽略任何媒体状态事件
  state.setPlaybackStatus('playing')
  assert.equal(state.playbackStatus.value, 'idle')

  state.selectVideo(videoA.id)
  assert.equal(state.playbackStatus.value, 'loading')
  state.setPlaybackStatus('playing')
  assert.equal(state.playbackStatus.value, 'playing')
  state.setPlaybackStatus('paused')
  assert.equal(state.playbackStatus.value, 'paused')
  state.setPlaybackStatus('playing')
  assert.equal(state.playbackStatus.value, 'playing')
  state.setPlaybackStatus('ended')
  assert.equal(state.playbackStatus.value, 'ended')
  // 播完后回拖进度条回到暂停态
  state.setPlaybackStatus('paused')
  assert.equal(state.playbackStatus.value, 'paused')

  // 播放失败后忽略迟到的 pause/playing/ended 事件，直到主动重试或切源
  state.markPlaybackFailed()
  assert.equal(state.playbackStatus.value, 'failed')
  assert.equal(state.playbackFailed.value, true)
  state.setPlaybackStatus('paused')
  state.setPlaybackStatus('playing')
  state.setPlaybackStatus('ended')
  assert.equal(state.playbackStatus.value, 'failed')

  // 切换到另一条视频时重置为加载态
  state.selectVideo(videoB.id)
  assert.equal(state.playbackStatus.value, 'loading')
  assert.equal(state.playbackFailed.value, false)

  // 重载课程后回到空闲态
  await state.loadCourse(courseId)
  assert.equal(state.playbackStatus.value, 'idle')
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

test('媒体时长只纠正当前视频已有的时长，未知时长仍隐藏，无效元数据不覆盖列表', async () => {
  const state = useStudentCoursePlayer({
    getCourseDetail: async () => studentCourse,
    listPublishedVideos: async () => [{ ...videoA }, { ...videoB }],
  })
  await state.loadCourse(courseId)
  state.selectVideo(videoA.id)
  for (const invalid of [0, -1, NaN, Infinity]) state.syncSelectedDuration(invalid)
  assert.equal(state.selectedVideo.value.durationSeconds, 75)
  state.syncSelectedDuration(3600)
  assert.equal(state.selectedVideo.value.durationSeconds, 3600)
  state.selectVideo(videoB.id)
  state.syncSelectedDuration(12)
  assert.deepEqual(state.videos.value.map(video => video.durationSeconds), [3600, null])
})

test('最后一条视频下架后区分刷新中、失败和确认空列表，重试不复用旧状态', async () => {
  let published = [videoA]
  const state = useStudentCoursePlayer({
    getCourseDetail: async () => studentCourse,
    listPublishedVideos: async () => published,
  })
  await state.loadCourse(courseId)
  state.updatePublished(null)
  assert.equal(state.view.value.videos, null)
  assert.equal(state.view.value.videoUnavailable, true)
  assert.equal(state.view.value.videoError, false)
  state.markRefreshFailed()
  assert.equal(state.view.value.videos, null)
  assert.equal(state.view.value.videoError, true)
  published = []
  await state.loadCourse(courseId)
  assert.deepEqual(state.view.value.videos, [])
  assert.ok(!state.view.value.videoError && !state.view.value.videoUnavailable)
})

test('刷新确认所选视频已下架时保留提示，改选后清除，仍可用的视频不因刷新失败丢失', async () => {
  const state = useStudentCoursePlayer({
    getCourseDetail: async () => studentCourse,
    listPublishedVideos: async () => [videoA, videoB],
  })
  await state.loadCourse(courseId)
  state.selectVideo(videoA.id)
  state.markPlaybackFailed()
  state.updatePublished([videoB])
  assert.equal(state.selectedVideoId.value, null)
  assert.equal(state.view.value.videoUnavailable, true)
  state.markRefreshFailed()
  assert.equal(state.view.value.videoError, false)
  assert.equal(state.selectVideo(videoB.id), true)
  assert.equal(state.view.value.videoUnavailable, false)
  state.denyAccess()
  state.markRefreshFailed()
  assert.deepEqual(state.view.value, { kind: 'unavailable' })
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
