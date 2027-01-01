import assert from 'node:assert/strict'
import test from 'node:test'

import {
  buildChapterSegments,
  buildSearchHitPins,
  computeReviewProgress,
  nudgeTimestamp,
} from '../src/timelineVisuals.ts'

test('buildChapterSegments 按时间比例切分并高亮左闭右开、重叠优先最近起点', () => {
  const chapters = [
    { chapter_id: 'c1', title: '导论', summary: '背景', start_seconds: 0, end_seconds: 60 },
    { chapter_id: 'c2', title: '傅里叶变换', summary: '核心', start_seconds: 60, end_seconds: 150 },
    { chapter_id: 'c3', title: '重叠补充', summary: '推导', start_seconds: 120, end_seconds: 180 },
    { chapter_id: 'bad', title: '非法区间', summary: '忽略', start_seconds: 100, end_seconds: 90 },
  ]

  assert.deepEqual(buildChapterSegments(chapters, null, 30), [])
  assert.deepEqual(buildChapterSegments(chapters, 0, 30), [])

  const at90 = buildChapterSegments(chapters, 200, 90)
  assert.equal(at90.length, 3)
  assert.equal(at90[0].progressPct, 100)
  assert.equal(at90[0].active, false)
  assert.equal(at90[1].active, true)
  assert.ok(Math.abs(at90[1].leftPct - 30) < 0.001)
  assert.ok(Math.abs(at90[1].widthPct - 45) < 0.001)
  assert.ok(Math.abs(at90[1].progressPct - (30 / 90) * 100) < 0.001)

  const at125 = buildChapterSegments(chapters, 200, 125)
  assert.equal(at125[1].active, false)
  assert.equal(at125[2].active, true)
})

test('buildSearchHitPins 仅保留当前视频命中并夹紧边缘坐标', () => {
  const hits = [
    { video_id: 'v1', segment_id: 's1', start_seconds: 0, text: '片头' },
    { video_id: 'v2', segment_id: 's2', start_seconds: 50, text: '其他视频' },
    { video_id: 'v1', segment_id: 's3', start_seconds: 100, text: '片尾' },
    { video_id: 'v1', segment_id: 's4', start_seconds: 120, text: '越界' },
    { video_id: 'v1', segment_id: 's5', start_seconds: 25, text: '中间' },
  ]
  const pins = buildSearchHitPins(hits, 'v1', 100)
  assert.deepEqual(pins.map(p => p.segmentId), ['s1', 's5', 's3'])
  assert.equal(pins[0].leftPct, 0.8)
  assert.equal(pins[1].leftPct, 25)
  assert.equal(pins[2].leftPct, 99.2)
  assert.deepEqual(buildSearchHitPins(hits, null, 100), [])
})

test('computeReviewProgress 精确汇总就绪度与发布门禁', () => {
  assert.deepEqual(computeReviewProgress(0, 0, 0, 0), {
    totalItems: 0,
    confirmedItems: 0,
    remainingItems: 0,
    percent: 0,
    readyToPublish: false,
  })
  assert.deepEqual(computeReviewProgress(10, 2, 4, 0), {
    totalItems: 14,
    confirmedItems: 12,
    remainingItems: 2,
    percent: 86,
    readyToPublish: false,
  })
  assert.deepEqual(computeReviewProgress(10, 0, 4, 0), {
    totalItems: 14,
    confirmedItems: 14,
    remainingItems: 0,
    percent: 100,
    readyToPublish: true,
  })
  assert.deepEqual(computeReviewProgress(210, 1, 3, 0), {
    totalItems: 213,
    confirmedItems: 212,
    remainingItems: 1,
    percent: 99,
    readyToPublish: false,
  })
  assert.equal(computeReviewProgress(10, 0, 0, 0).readyToPublish, false)
})

test('nudgeTimestamp 避免浮点尾数并夹紧至视频时长范围', () => {
  assert.equal(nudgeTimestamp('0.1', 0.2, 60), '0.3')
  assert.equal(nudgeTimestamp('0.2', -0.5, 60), '0')
  assert.equal(nudgeTimestamp('59.8', 0.5, 60), '60')
  assert.equal(nudgeTimestamp('abc', 1.5, 60), '1.5')
  assert.equal(nudgeTimestamp(12.34, 0, 60), '12.3')
})
