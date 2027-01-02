import assert from 'node:assert/strict'
import test from 'node:test'

import {
  PLAYBACK_RATES,
  analyzeBatchMemberGrants,
  buildWebVtt,
  escapeWebVttText,
  filterReviewRows,
  findActiveCaptionText,
  formatCaptionDisplayText,
  formatPlaybackRate,
  formatVttTimestamp,
  getPublishBlockReason,
  hasShowingCaptionTrack,
  isSupportedMp4File,
  isVideoInFullscreen,
  isVideoInPictureInPicture,
  loadCcEnabled,
  loadLastSelectedVideoId,
  loadPlaybackRate,
  loadSavedPlaybackTime,
  nextPlaybackRate,
  parseAppLocation,
  parseBatchUsernames,
  reconcileNativeTrackChange,
  resolveNativeTrackMode,
  saveCcEnabled,
  saveLastSelectedVideoId,
  savePlaybackRate,
  savePlaybackTime,
  suggestVideoTitle,
  syncVideoCaptionTracks,
} from '../src/learningHelpers.ts'

function memoryStorage() {
  const map = new Map()
  return {
    getItem: key => (map.has(key) ? map.get(key) : null),
    setItem: (key, value) => { map.set(key, String(value)) },
    removeItem: key => { map.delete(key) },
  }
}

function throwingStorage() {
  return {
    getItem: () => { throw new Error('denied') },
    setItem: () => { throw new Error('quota') },
    removeItem: () => { throw new Error('denied') },
  }
}

test('suggestVideoTitle 去除末尾 mp4 后缀并保留合法文件名', () => {
  assert.equal(suggestVideoTitle('第01讲_信号与系统.mp4'), '第01讲_信号与系统')
  assert.equal(suggestVideoTitle('  Lecture 2.MP4  '), 'Lecture 2')
  assert.equal(suggestVideoTitle('.mp4'), '.mp4')
  assert.equal(suggestVideoTitle('   '), '')
  assert.equal(suggestVideoTitle('无后缀标题'), '无后缀标题')
})

test('parseBatchUsernames 支持多种分隔符拆分并按原序去重', () => {
  const raw = ' alice, bob，charlie、alice\n\tdave；bob  eve  '
  assert.deepEqual(parseBatchUsernames(raw), ['alice', 'bob', 'charlie', 'dave', 'eve'])
  assert.deepEqual(parseBatchUsernames(' , \n ; '), [])
  assert.deepEqual(parseBatchUsernames('Alice alice'), ['Alice', 'alice'])
})

test('getPublishBlockReason 按优先级准确返回不可发布原因', () => {
  assert.equal(
    getPublishBlockReason({ locked: true, editing: true, ready: false, unconfirmedSubtitles: 2, unconfirmedChapters: 1 }),
    '请先保存或取消当前编辑',
  )
  assert.equal(
    getPublishBlockReason({ locked: false, editing: false, ready: false, unconfirmedSubtitles: 0, unconfirmedChapters: 0 }),
    '字幕与章节尚未就绪',
  )
  assert.equal(
    getPublishBlockReason({ locked: false, editing: false, ready: true, unconfirmedSubtitles: 3, unconfirmedChapters: 2 }),
    '尚有 3 句字幕、2 个章节未确认',
  )
  assert.equal(
    getPublishBlockReason({ locked: false, editing: false, ready: true, unconfirmedSubtitles: 4, unconfirmedChapters: 0 }),
    '尚有 4 句字幕未确认',
  )
  assert.equal(
    getPublishBlockReason({ locked: false, editing: false, ready: true, unconfirmedSubtitles: 0, unconfirmedChapters: 1 }),
    '尚有 1 个章节未确认',
  )
  assert.equal(
    getPublishBlockReason({ locked: true, editing: false, ready: true, unconfirmedSubtitles: 0, unconfirmedChapters: 0 }),
    '当前有操作进行中或审核稿需刷新',
  )
  assert.equal(
    getPublishBlockReason({ locked: false, editing: false, ready: true, unconfirmedSubtitles: 0, unconfirmedChapters: 0 }),
    '',
  )
})

test('filterReviewRows 支持仅看未确认与多字段大小写不敏感检索', () => {
  const rows = [
    { id: '1', confirmation: 'confirmed', text: '欢迎学习傅里叶变换' },
    { id: '2', confirmation: 'pending', text: '边界条件 Fourier Analysis' },
    { id: '3', confirmation: 'pending', title: '小结', summary: '总结傅里叶级数' },
  ]
  assert.deepEqual(filterReviewRows(rows, { onlyPending: false, query: '' }).map(r => r.id), ['1', '2', '3'])
  assert.deepEqual(filterReviewRows(rows, { onlyPending: true, query: '' }).map(r => r.id), ['2', '3'])
  assert.deepEqual(filterReviewRows(rows, { onlyPending: false, query: '傅里叶' }).map(r => r.id), ['1', '3'])
  assert.deepEqual(filterReviewRows(rows, { onlyPending: true, query: 'fourier' }).map(r => r.id), ['2'])
  assert.deepEqual(filterReviewRows(rows, { onlyPending: true, query: '不存在' }), [])
})

test('findActiveCaptionText 按左闭右开匹配，重叠优先最近起点并反映修订结果', () => {
  const segments = [
    { start_seconds: 0, end_seconds: 5, text: '第一句' },
    { start_seconds: 3, end_seconds: 7, text: '重叠新句' },
    { start_seconds: 8, end_seconds: 12, text: '第三句' },
  ]
  assert.equal(findActiveCaptionText(segments, null), '')
  assert.equal(findActiveCaptionText(segments, NaN), '')
  assert.equal(findActiveCaptionText(segments, 0), '第一句')
  assert.equal(findActiveCaptionText(segments, 2.99), '第一句')
  assert.equal(findActiveCaptionText(segments, 3), '重叠新句')
  assert.equal(findActiveCaptionText(segments, 7), '')
  assert.equal(findActiveCaptionText(segments, 8), '第三句')
  assert.equal(findActiveCaptionText(segments, 12), '')
  assert.equal(findActiveCaptionText([], 1), '')

  const revised = segments.map((s, idx) => (idx === 2 ? { ...s, text: '修订后第三句' } : s))
  assert.equal(findActiveCaptionText(revised, 9), '修订后第三句')
})

test('formatVttTimestamp 与 buildWebVtt 正确生成合法 WebVTT 并过滤无效片段', () => {
  assert.equal(formatVttTimestamp(-2), '00:00:00.000')
  assert.equal(formatVttTimestamp(NaN), '00:00:00.000')
  assert.equal(formatVttTimestamp(65.325), '00:01:05.325')
  assert.equal(formatVttTimestamp(3661.5), '01:01:01.500')

  const vtt = buildWebVtt([
    { start_seconds: 0, end_seconds: 2.5, text: '第一句 A --> B' },
    { start_seconds: 3, end_seconds: 3, text: '零时长跳过' },
    { start_seconds: 4, end_seconds: 6, text: '   ' },
    { start_seconds: 5, end_seconds: 8.2, text: '第二句' },
  ])
  assert.equal(
    vtt,
    'WEBVTT\n\n00:00:00.000 --> 00:00:02.500\n第一句 A --&gt; B\n\n00:00:05.000 --> 00:00:08.200\n第二句\n',
  )
  assert.equal(buildWebVtt([]), 'WEBVTT\n')
})

test('断点续播存储忽略开头与片尾并按用户严格隔离', () => {
  const storage = memoryStorage()
  // 旧版不带 userId 的键不得被新账号继承
  storage.setItem('coursemind:pos:v1:c1:v1', '55')
  storage.setItem('coursemind:last-video:v1:c1', 'vid-legacy')
  assert.equal(loadSavedPlaybackTime(storage, 'u1', 'c1', 'v1', 120), null)
  assert.equal(loadLastSelectedVideoId(storage, 'u1', 'c1'), null)

  savePlaybackTime(storage, 'u1', 'c1', 'v1', 2.4, 120)
  assert.equal(loadSavedPlaybackTime(storage, 'u1', 'c1', 'v1', 120), null)

  savePlaybackTime(storage, 'u1', 'c1', 'v1', 42.9, 120)
  assert.equal(loadSavedPlaybackTime(storage, 'u1', 'c1', 'v1', 120), 42)
  assert.equal(loadSavedPlaybackTime(storage, 'u2', 'c1', 'v1', 120), null)
  assert.equal(loadSavedPlaybackTime(storage, 'u1', 'c1', 'v1', 45), null)

  // 接近片尾时清除断点
  savePlaybackTime(storage, 'u1', 'c1', 'v1', 117, 120)
  assert.equal(loadSavedPlaybackTime(storage, 'u1', 'c1', 'v1', 120), null)

  // 缺少 userId 时不读写
  savePlaybackTime(storage, '', 'c1', 'v1', 30, 120)
  assert.equal(loadSavedPlaybackTime(storage, '', 'c1', 'v1', 120), null)
})

test('上次观看视频、倍速与 CC 偏好读写正确且异常存储不崩溃', () => {
  const storage = memoryStorage()
  saveLastSelectedVideoId(storage, 'u1', 'c1', 'vid-2')
  assert.equal(loadLastSelectedVideoId(storage, 'u1', 'c1'), 'vid-2')
  assert.equal(loadLastSelectedVideoId(storage, 'u2', 'c1'), null)
  assert.equal(loadLastSelectedVideoId(storage, 'u1', 'c2'), null)

  assert.equal(loadPlaybackRate(storage), 1)
  savePlaybackRate(storage, 1.5)
  assert.equal(loadPlaybackRate(storage), 1.5)
  storage.setItem('coursemind:rate:v1', '9.9')
  assert.equal(loadPlaybackRate(storage), 1)

  assert.equal(loadCcEnabled(storage), true)
  saveCcEnabled(storage, false)
  assert.equal(loadCcEnabled(storage), false)

  const bad = throwingStorage()
  assert.doesNotThrow(() => savePlaybackTime(bad, 'u1', 'c1', 'v1', 30, 100))
  assert.equal(loadSavedPlaybackTime(bad, 'u1', 'c1', 'v1', 100), null)
  assert.doesNotThrow(() => saveLastSelectedVideoId(bad, 'u1', 'c1', 'v1'))
  assert.equal(loadLastSelectedVideoId(bad, 'u1', 'c1'), null)
  assert.equal(loadPlaybackRate(bad), 1)
  assert.equal(loadCcEnabled(bad), true)
})

test('isSupportedMp4File 严格拒绝 txt 等非 MP4 文件', () => {
  assert.equal(isSupportedMp4File({ name: 'lecture.mp4', type: 'video/mp4' }), true)
  assert.equal(isSupportedMp4File({ name: 'LECTURE.MP4', type: '' }), true)
  assert.equal(isSupportedMp4File({ name: 'notes.txt', type: 'text/plain' }), false)
  assert.equal(isSupportedMp4File({ name: 'notes.txt', type: '' }), false)
  assert.equal(isSupportedMp4File({ name: 'clip.mov', type: 'video/mp4' }), false)
  assert.equal(isSupportedMp4File({ name: 'clip', type: 'video/mp4' }), true)
  assert.equal(isSupportedMp4File({ name: '', type: 'video/mp4' }), false)
})

test('analyzeBatchMemberGrants 识别已有成员角色变更与受保护教师账号', () => {
  const existing = [
    { username: 'TeacherA', role: 'teacher' },
    { username: 'stu_01', role: 'student' },
    { username: 'ta_01', role: 'ta' },
  ]
  const res = analyzeBatchMemberGrants(['teachera', 'STU_01', 'ta_01', 'new_user'], existing, 'ta')
  assert.deepEqual(res.protectedTeachers, ['TeacherA'])
  assert.deepEqual(res.roleChanges, [
    { username: 'stu_01', fromRole: 'student', toRole: 'ta' },
  ])
  const res2 = analyzeBatchMemberGrants(['ta_01', 'new_user'], existing, 'student')
  assert.deepEqual(res2.protectedTeachers, [])
  assert.deepEqual(res2.roleChanges, [
    { username: 'ta_01', fromRole: 'ta', toRole: 'student' },
  ])
})

test('nextPlaybackRate 与 formatPlaybackRate 按标准档位循环', () => {
  assert.deepEqual(PLAYBACK_RATES, [0.75, 1, 1.25, 1.5, 2])
  assert.equal(nextPlaybackRate(0.75), 1)
  assert.equal(nextPlaybackRate(1), 1.25)
  assert.equal(nextPlaybackRate(2), 0.75)
  assert.equal(nextPlaybackRate(1.3), 1)
  assert.equal(formatPlaybackRate(1), '1.0×')
  assert.equal(formatPlaybackRate(1.25), '1.25×')
  assert.equal(formatPlaybackRate(2), '2.0×')
})

test('formatCaptionDisplayText 去常规行文标点、句间改单空格并保留数学/数字/代码符号', () => {
  assert.equal(formatCaptionDisplayText(''), '')
  assert.equal(formatCaptionDisplayText('，。！？；：、“”‘’《》…—'), '')
  assert.equal(formatCaptionDisplayText('欢迎来到本课程，今天我们学习有限差分法。'), '欢迎来到本课程 今天我们学习有限差分法')
  assert.equal(formatCaptionDisplayText('第一步：划分网格。第二步：近似导数！'), '第一步 划分网格 第二步 近似导数')
  assert.equal(formatCaptionDisplayText('什么叫“边界条件”？见《数值分析》。'), '什么叫边界条件 见数值分析')
  assert.equal(formatCaptionDisplayText('圆周率约 3.14，版本 v0.3，时间 1:58，比例 1:2。'), '圆周率约 3.14 版本 v0.3 时间 1:58 比例 1:2')
  assert.equal(formatCaptionDisplayText('样本数 1,000，准确率 0.05%，复杂度 O(n)！'), '样本数 1,000 准确率 0.05% 复杂度 O(n)')
  assert.equal(formatCaptionDisplayText('使用 C++ 的 std::vector，以及 foo.bar() 和 x-y。'), '使用 C++ 的 std::vector 以及 foo.bar() 和 x-y')
  assert.equal(formatCaptionDisplayText("Don't forget f'(x) = 2x, \"please\" wait..."), "Don't forget f'(x) = 2x please wait")
  assert.equal(formatCaptionDisplayText('第一行，结束。\r\n\r\n第二行；继续！'), '第一行 结束\n第二行 继续')
  assert.equal(formatCaptionDisplayText('第一句 A --> B。'), '第一句 A --> B')
  // PR 评审回归：数学与代码运算符完整保留
  assert.equal(formatCaptionDisplayText('若 a != b 且 !ready，返回。阶乘 5! = 120。'), '若 a != b 且 !ready 返回 阶乘 5! = 120')
  assert.equal(formatCaptionDisplayText('a !== b，!(a && b)，n! = 120，(n - 1)!'), 'a !== b !(a && b) n! = 120 (n - 1)!')
  assert.equal(formatCaptionDisplayText('flag ? a : b，x > 0 ? 1 : -1，obj?.prop ?? fallback'), 'flag ? a : b x > 0 ? 1 : -1 obj?.prop ?? fallback')
  assert.equal(formatCaptionDisplayText('误差为 .05，负值 -.5，数组 arr[1:3]，海象 x := 1。'), '误差为 .05 负值 -.5 数组 arr[1:3] 海象 x := 1')
  assert.equal(formatCaptionDisplayText('for (i = 0; i < n; i++)，f(x, y)，std::map<int, int>'), 'for (i = 0; i < n; i++) f(x, y) std::map<int, int>')
  assert.equal(formatCaptionDisplayText('Hello! Next. How are you? Fine. Note: first.'), 'Hello Next How are you Fine Note first')
  assert.equal(formatCaptionDisplayText('x = a || b; return x;'), 'x = a || b return x')
  // 二轮复审回归：空格逻辑非、连续导数撇号、各类三元空格变体及 ?. / ?? 混合
  assert.equal(formatCaptionDisplayText('if (!ready) return'), 'if (!ready) return')
  assert.equal(formatCaptionDisplayText('if (! ready) return'), 'if (! ready) return')
  assert.equal(formatCaptionDisplayText('a && ! b，! (a && b)，! ready'), 'a && ! b ! (a && b) ! ready')
  assert.equal(formatCaptionDisplayText('Hello ! 你好 !'), 'Hello 你好')
  assert.equal(formatCaptionDisplayText("f''(x) = 2，f'''(x) = 0"), "f''(x) = 2 f'''(x) = 0")
  assert.equal(formatCaptionDisplayText("y'' + 2y' + y = 0，(fg)' = f'g + fg'"), "y'' + 2y' + y = 0 (fg)' = f'g + fg'")
  assert.equal(formatCaptionDisplayText("不要保留 'hello' 的单引号。"), '不要保留 hello 的单引号')
  assert.equal(formatCaptionDisplayText('flag ? a:b'), 'flag ? a:b')
  assert.equal(formatCaptionDisplayText('flag? a : b'), 'flag? a : b')
  assert.equal(formatCaptionDisplayText('flag?a:b'), 'flag?a:b')
  assert.equal(formatCaptionDisplayText('flag ? a: b'), 'flag ? a: b')
  assert.equal(formatCaptionDisplayText('flag ? a :b'), 'flag ? a :b')
  assert.equal(formatCaptionDisplayText('flag ? obj?.name : fallback'), 'flag ? obj?.name : fallback')
  assert.equal(formatCaptionDisplayText('flag ? a ?? b : c'), 'flag ? a ?? b : c')
  assert.equal(formatCaptionDisplayText('flag ? std::max(a, b) : 0'), 'flag ? std::max(a, b) : 0')
  assert.equal(formatCaptionDisplayText('a ? (b ? c : d) : e'), 'a ? (b ? c : d) : e')
  assert.equal(formatCaptionDisplayText('def f(x: int)'), 'def f(x: int)')
  // 三轮复审回归：方括号内三元表达式及切片/嵌套混合
  assert.equal(formatCaptionDisplayText('arr[flag ? 1 : 0]'), 'arr[flag ? 1 : 0]')
  assert.equal(formatCaptionDisplayText('[ok ? x : y]'), '[ok ? x : y]')
  assert.equal(formatCaptionDisplayText('arr[i > 0 ? i : 0]'), 'arr[i > 0 ? i : 0]')
  assert.equal(formatCaptionDisplayText('flag ? arr[1:2] : arr[3:4]'), 'flag ? arr[1:2] : arr[3:4]')
  assert.equal(formatCaptionDisplayText('arr[flag ? b[1:2] : b[3:4]]'), 'arr[flag ? b[1:2] : b[3:4]]')
  assert.equal(formatCaptionDisplayText('arr[flag ? (x ? 1 : 2) : 0]'), 'arr[flag ? (x ? 1 : 2) : 0]')
  assert.equal(formatCaptionDisplayText('arr[1:2]，arr[:5]，arr[1:]'), 'arr[1:2] arr[:5] arr[1:]')
})

test('escapeWebVttText 与 buildWebVtt 正确转义特殊字符并保证回读与浮层一致', () => {
  assert.equal(escapeWebVttText('a & b < c > d'), 'a &amp; b &lt; c &gt; d')
  const decodeVttEntities = text => text
    .replaceAll('&lt;', '<')
    .replaceAll('&gt;', '>')
    .replaceAll('&amp;', '&')

  const segments = [
    { start_seconds: 0, end_seconds: 3, text: '当 x < y 时继续循环。' },
    { start_seconds: 3, end_seconds: 6, text: '用 std::vector<int> 保存。' },
    { start_seconds: 6, end_seconds: 9, text: '若 a && b 且 A --> B。' },
    { start_seconds: 9, end_seconds: 12, text: "if (! ready) return，f''(x) = 2，flag ? obj?.name : fallback，flag ? a:b" },
    { start_seconds: 12, end_seconds: 15, text: 'arr[flag ? 1 : 0]，arr[i > 0 ? i : 0]' },
  ]
  const vtt = buildWebVtt(segments)
  const blocks = vtt.trim().split('\n\n').slice(1)
  assert.equal(blocks.length, 5)

  blocks.forEach((block, idx) => {
    const [timing, ...payloadLines] = block.split('\n')
    assert.match(timing, /^\d{2}:\d{2}:\d{2}\.\d{3} --> \d{2}:\d{2}:\d{2}\.\d{3}$/)
    const payload = payloadLines.join('\n')
    assert.doesNotMatch(payload, /[<>]|-->|&(?!(?:amp|lt|gt);)/)
    const sampleTime = segments[idx].start_seconds + 0.5
    assert.equal(decodeVttEntities(payload), findActiveCaptionText(segments, sampleTime))
  })
})

test('findActiveCaptionText 与 buildWebVtt 自动应用画面无标点格式化', () => {
  const segments = [
    { start_seconds: 0, end_seconds: 4, text: '你好，世界！这是第二句。' },
    { start_seconds: 4, end_seconds: 6, text: '……！？' },
    { start_seconds: 6, end_seconds: 10, text: '时间 1:58，π≈3.14。' },
  ]
  assert.equal(findActiveCaptionText(segments, 1), '你好 世界 这是第二句')
  assert.equal(findActiveCaptionText(segments, 5), '')
  assert.equal(findActiveCaptionText(segments, 7), '时间 1:58 π≈3.14')
  assert.equal(
    buildWebVtt(segments),
    'WEBVTT\n\n00:00:00.000 --> 00:00:04.000\n你好 世界 这是第二句\n\n00:00:06.000 --> 00:00:10.000\n时间 1:58 π≈3.14\n',
  )
})

test('resolveNativeTrackMode 与全屏/画中画轨道同步仅作用于字幕轨且避免无谓写入', () => {
  assert.equal(resolveNativeTrackMode({ ccEnabled: true, isFullscreen: false, isPictureInPicture: false }), 'hidden')
  assert.equal(resolveNativeTrackMode({ ccEnabled: false, isFullscreen: true, isPictureInPicture: false }), 'hidden')
  assert.equal(resolveNativeTrackMode({ ccEnabled: true, isFullscreen: true, isPictureInPicture: false }), 'showing')
  assert.equal(resolveNativeTrackMode({ ccEnabled: true, isFullscreen: false, isPictureInPicture: true }), 'showing')

  const video = { textTracks: [], webkitDisplayingFullscreen: false }
  const other = { textTracks: [] }
  assert.equal(isVideoInFullscreen(video, { fullscreenElement: video }), true)
  assert.equal(isVideoInFullscreen(video, { webkitFullscreenElement: video }), true)
  assert.equal(isVideoInFullscreen(video, { fullscreenElement: other }), false)
  assert.equal(isVideoInFullscreen({ webkitDisplayingFullscreen: true }, null), true)
  assert.equal(isVideoInPictureInPicture(video, { pictureInPictureElement: video }), true)
  assert.equal(isVideoInPictureInPicture(video, { pictureInPictureElement: other }), false)
  assert.equal(isVideoInPictureInPicture(null, { pictureInPictureElement: video }), false)

  let subWrites = 0
  const track = (kind, mode) => {
    let current = mode
    return {
      kind,
      get mode() { return current },
      set mode(next) { subWrites += 1; current = next },
    }
  }
  const subtitle = track('subtitles', 'hidden')
  const caption = track('captions', 'disabled')
  const untyped = track(undefined, 'hidden')
  const chapters = track('chapters', 'hidden')
  const metadata = track('metadata', 'disabled')
  const mockVideo = { textTracks: [subtitle, caption, untyped, chapters, metadata] }

  syncVideoCaptionTracks(mockVideo, 'showing')
  assert.equal(subtitle.mode, 'showing')
  assert.equal(caption.mode, 'showing')
  assert.equal(untyped.mode, 'showing')
  assert.equal(chapters.mode, 'hidden')
  assert.equal(metadata.mode, 'disabled')
  assert.equal(subWrites, 3)

  // 已处于目标模式时不再重复写入
  syncVideoCaptionTracks(mockVideo, 'showing')
  assert.equal(subWrites, 3)

  syncVideoCaptionTracks(mockVideo, 'hidden')
  assert.equal(subtitle.mode, 'hidden')
  assert.equal(caption.mode, 'hidden')
  assert.equal(untyped.mode, 'hidden')
  assert.equal(subWrites, 6)
})

test('hasShowingCaptionTrack 与 reconcileNativeTrackChange 协调原生手动开关并避免双层字幕', () => {
  assert.equal(resolveNativeTrackMode({ ccEnabled: true, isFullscreen: false, isPictureInPicture: false, preferNativeTrack: true }), 'showing')
  assert.equal(resolveNativeTrackMode({ ccEnabled: false, isFullscreen: false, isPictureInPicture: false, preferNativeTrack: true }), 'hidden')

  assert.equal(hasShowingCaptionTrack({ textTracks: [{ kind: 'chapters', mode: 'showing' }, { kind: 'metadata', mode: 'showing' }] }), false)
  assert.equal(hasShowingCaptionTrack({ textTracks: [{ kind: 'subtitles', mode: 'showing' }] }), true)
  assert.equal(hasShowingCaptionTrack({ textTracks: [{ kind: 'captions', mode: 'showing' }] }), true)
  assert.equal(hasShowingCaptionTrack(null), false)

  // 普通模式 cc=true，用户从原生菜单手动开启字幕 -> 隐藏自定义浮层，无双层
  assert.deepEqual(
    reconcileNativeTrackChange({
      ccEnabled: true,
      isFullscreen: false,
      isPictureInPicture: false,
      preferNativeTrack: false,
      wasNativeShowing: false,
      nowShowing: true,
    }),
    { ccEnabled: true, preferNativeTrack: true, wasNativeShowing: true, nativeCaptionActive: true },
  )

  // 普通模式 cc=false，用户从原生菜单手动开启字幕 -> 同步开启 cc 并隐藏自定义浮层
  assert.deepEqual(
    reconcileNativeTrackChange({
      ccEnabled: false,
      isFullscreen: false,
      isPictureInPicture: false,
      preferNativeTrack: false,
      wasNativeShowing: false,
      nowShowing: true,
    }),
    { ccEnabled: true, preferNativeTrack: true, wasNativeShowing: true, nativeCaptionActive: true },
  )

  // 手动开启后又从原生菜单关闭 -> 同步关闭 cc，不回弹自定义浮层
  assert.deepEqual(
    reconcileNativeTrackChange({
      ccEnabled: true,
      isFullscreen: false,
      isPictureInPicture: false,
      preferNativeTrack: true,
      wasNativeShowing: true,
      nowShowing: false,
    }),
    { ccEnabled: false, preferNativeTrack: false, wasNativeShowing: false, nativeCaptionActive: false },
  )

  // 普通模式初始化 hidden 触发 change -> 不误关 cc
  assert.deepEqual(
    reconcileNativeTrackChange({
      ccEnabled: true,
      isFullscreen: false,
      isPictureInPicture: false,
      preferNativeTrack: false,
      wasNativeShowing: false,
      nowShowing: false,
    }),
    { ccEnabled: true, preferNativeTrack: false, wasNativeShowing: false, nativeCaptionActive: false },
  )

  // 全屏中从原生菜单关闭字幕 -> 同步关闭 cc，退出全屏保持关闭
  assert.deepEqual(
    reconcileNativeTrackChange({
      ccEnabled: true,
      isFullscreen: true,
      isPictureInPicture: false,
      preferNativeTrack: false,
      wasNativeShowing: true,
      nowShowing: false,
    }),
    { ccEnabled: false, preferNativeTrack: false, wasNativeShowing: false, nativeCaptionActive: true },
  )
})

test('parseAppLocation 正确解析学生端与管理审核端 URL 参数', () => {
  assert.deepEqual(parseAppLocation(''), {
    studentCourseId: null,
    manageCourseId: null,
    reviewVideoId: null,
  })
  assert.deepEqual(parseAppLocation('?course=abc-123'), {
    studentCourseId: 'abc-123',
    manageCourseId: null,
    reviewVideoId: null,
  })
  assert.deepEqual(parseAppLocation('?manage=c-1&review=v-2'), {
    studentCourseId: null,
    manageCourseId: 'c-1',
    reviewVideoId: 'v-2',
  })
  assert.deepEqual(parseAppLocation('?course='), {
    studentCourseId: '',
    manageCourseId: null,
    reviewVideoId: null,
  })
})
