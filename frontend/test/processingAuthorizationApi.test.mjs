import assert from 'node:assert/strict'
import test from 'node:test'

import {
  ApiError, confirmProcessingAuthorization, getProcessingAuthorization, revokeProcessingAuthorization,
} from '../src/api.ts'

const courseId = '22222222-2222-4222-8222-222222222222'
const videoId = '33333333-3333-4333-8333-333333333333'
const url = `/api/courses/${courseId}/videos/${videoId}/processing-authorization`
const scope = {
  services: ['asr'], data_categories: ['audio'], recipients: { asr: 'bailian' },
  purpose: 'subtitle_generation', valid_until: null,
}
const record = {
  ...scope,
  authorization_id: '44444444-4444-4444-8444-444444444444',
  confirmed_by: '11111111-1111-4111-8111-111111111111',
  confirmed_at: '2026-12-12T04:00:00Z',
  revoked_at: null,
}

test('查询可读取有效授权、历史空接收方授权或空授权', async t => {
  const controller = new AbortController()
  const legacyRecord = { ...record, recipients: null }
  const results = [record, legacyRecord, { authorization: null }]
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    assert.equal(path, url)
    assert.equal(options.signal, controller.signal)
    return Response.json(results.shift())
  })
  assert.deepEqual(await getProcessingAuthorization(courseId, videoId, controller.signal), record)
  assert.deepEqual(await getProcessingAuthorization(courseId, videoId, controller.signal), legacyRecord)
  assert.equal(await getProcessingAuthorization(courseId, videoId, controller.signal), null)
})

test('确认和撤销使用指定视频，确认只提交外发范围，撤销接受空响应', async t => {
  const controller = new AbortController()
  const calls = []
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    assert.equal(path, url)
    assert.equal(options.signal, controller.signal)
    calls.push(options.method)
    if (options.method === 'POST') {
      assert.equal(options.headers['Content-Type'], 'application/json')
      assert.deepEqual(JSON.parse(options.body), scope)
      return Response.json(record, { status: 201 })
    }
    assert.equal(options.body, undefined)
    return new Response(null, { status: 204 })
  })
  assert.deepEqual(await confirmProcessingAuthorization(courseId, videoId, scope, controller.signal), record)
  await revokeProcessingAuthorization(courseId, videoId, controller.signal)
  assert.deepEqual(calls, ['POST', 'DELETE'])
})

test('撤销被拒绝时调用方收到后端权限错误', async t => {
  t.mock.method(globalThis, 'fetch', async () => Response.json(
    { detail: { code: 'FORBIDDEN' } }, { status: 403 },
  ))
  await assert.rejects(
    revokeProcessingAuthorization(courseId, videoId),
    error => error instanceof ApiError && error.status === 403 && error.code === 'FORBIDDEN',
  )
})

for (const writeMethod of ['POST', 'DELETE']) {
  test(`在途 ${writeMethod} 结束前重开同一视频等待同步，其他视频仍可读取`, async t => {
    let finishWrite
    const writeResponse = new Promise(resolve => { finishWrite = resolve })
    const calls = []
    const otherVideoId = '55555555-5555-4555-8555-555555555555'
    const expected = writeMethod === 'POST' ? record : null
    t.mock.method(globalThis, 'fetch', async (path, options) => {
      calls.push([path, options.method ?? 'GET'])
      if (options.method === writeMethod) return writeResponse
      return Response.json(path === url && expected ? expected : { authorization: null })
    })

    const write = writeMethod === 'POST'
      ? confirmProcessingAuthorization(courseId, videoId, scope)
      : revokeProcessingAuthorization(courseId, videoId)
    const closed = new AbortController()
    const canceled = getProcessingAuthorization(courseId, videoId, closed.signal)
    closed.abort()
    const reopen = getProcessingAuthorization(courseId, videoId)
    assert.equal(await getProcessingAuthorization(courseId, otherVideoId), null)
    assert.deepEqual(calls, [[url, writeMethod], [url.replace(videoId, otherVideoId), 'GET']])
    finishWrite(expected ? Response.json(expected, { status: 201 }) : new Response(null, { status: 204 }))
    await write
    await assert.rejects(canceled, { name: 'AbortError' })
    assert.deepEqual(await reopen, expected)
    assert.deepEqual(calls.at(-1), [url, 'GET'])
    assert.equal(calls.length, 3)
  })
}

test('在途确认失败后重开仍可读取原授权', async t => {
  t.mock.method(globalThis, 'fetch', async (_path, options) => options.method === 'POST'
    ? Response.json({ detail: { code: 'VIDEO_SERVICE_UNAVAILABLE' } }, { status: 503 })
    : Response.json(record))
  const write = confirmProcessingAuthorization(courseId, videoId, scope)
  const reopen = getProcessingAuthorization(courseId, videoId)
  await assert.rejects(write, { status: 503 })
  assert.deepEqual(await reopen, record)
})
