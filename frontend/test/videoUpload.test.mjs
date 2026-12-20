import assert from 'node:assert/strict'
import test from 'node:test'

import { createVideoUploader } from '../src/videoUpload.ts'

function tabStorage() {
  const entries = new Map()
  return {
    entries,
    getItem: id => entries.get(id) ?? null,
    setItem: (id, key) => entries.set(id, key),
    removeItem: id => entries.delete(id),
  }
}

function video(content = 'fixture', name = 'lecture.mp4') {
  return new File([content], name, { type: 'video/mp4', lastModified: 123 })
}

// 模拟后端先入库，随后客户端丢失回执。服务端按幂等键返回首次保存的视频。
function server() {
  const records = new Map()
  const keys = []
  const send = async (_course, _file, _title, _signal, key) => {
    keys.push(key)
    if (!records.has(key)) {
      records.set(key, { id: records.size + 1 })
      throw new TypeError('response lost')
    }
    return records.get(key)
  }
  return { records, keys, send }
}

for (const reload of [false, true]) {
  test(`${reload ? '刷新后' : '当前页面'}重选同一文件，仅首次请求入库`, async () => {
    const storage = tabStorage()
    const { send, records, keys } = server()
    const upload = createVideoUploader(send, storage)
    await assert.rejects(upload('teacher', 'A', video(), '  第一讲  '), /response lost/)
    const retry = reload ? createVideoUploader(send, storage) : upload
    const receipt = await retry('teacher', 'A', video(), '第一讲')
    assert.equal(receipt.id, 1)
    assert.equal(keys[0], keys[1])
    assert.equal(records.size, 1)
    assert.equal(storage.entries.size, 0)
  })
}

test('提交其他标题后改回原标题，保留两次未确认的上传并分别清除', async () => {
  const storage = tabStorage()
  const { send, keys } = server()
  const upload = createVideoUploader(send, storage)
  const file = video()
  await assert.rejects(upload('teacher', 'A', file, '第一讲'), /response lost/)
  await assert.rejects(upload('teacher', 'A', file, '修订版'), /response lost/)
  assert.notEqual(keys[0], keys[1])
  assert.equal(storage.entries.size, 2)
  assert.equal((await upload('teacher', 'A', file, '第一讲')).id, 1)
  assert.equal(storage.entries.size, 1)
  assert.equal((await upload('teacher', 'A', file, '修订版')).id, 2)
  assert.equal(storage.entries.size, 0)
})

test('空标题和显式使用原文件名按同一标题重试', async () => {
  const { send } = server()
  const upload = createVideoUploader(send, tabStorage())
  await assert.rejects(upload('teacher', 'A', video(), '  '), /response lost/)
  assert.equal((await upload('teacher', 'A', video(), 'lecture.mp4')).id, 1)
})

test('不同上传人、课程或原文件名互不复用，不在会话存储中写入明文信息', async () => {
  const storage = tabStorage()
  const { send, records } = server()
  const upload = createVideoUploader(send, storage)
  for (const [user, course, file] of [
    ['teacher', 'course-A', video()],
    ['another', 'course-A', video()],
    ['teacher', 'course-B', video()],
    ['teacher', 'course-A', video('fixture', 'other.mp4')],
  ]) {
    await assert.rejects(upload(user, course, file, '课程第一讲'), /response lost/)
  }
  assert.equal(records.size, 4)
  assert.equal(storage.entries.size, 4)
  assert.doesNotMatch(JSON.stringify([...storage.entries]), /teacher|another|course-|\.mp4|fixture|课程第一讲/)
})

test('同名、同大小、同修改时间的视频在第二个分块内容不同时应分别上传', async () => {
  const { send, records } = server()
  const upload = createVideoUploader(send, tabStorage())
  const bytes = new Uint8Array(8 * 1024 * 1024 + 1)
  const first = video(bytes)
  bytes[4 * 1024 * 1024 + 1] = 1
  const second = video(bytes)
  await assert.rejects(upload('teacher', 'A', first, ''), /response lost/)
  await assert.rejects(upload('teacher', 'A', second, ''), /response lost/)
  assert.equal(records.size, 2)
})

test('没有 SubtleCrypto 时仍能复用原文件指纹', async (t) => {
  const { send } = server()
  const upload = createVideoUploader(send, tabStorage())
  await assert.rejects(upload('teacher', 'A', video(), ''), /response lost/)
  t.mock.getter(crypto, 'subtle', () => undefined)
  assert.equal((await upload('teacher', 'A', video(), '')).id, 1)
})

test('存储被禁用时仍支持当前页面重试，收到成功回执后允许再次上传', async () => {
  const unavailable = () => { throw new Error('storage unavailable') }
  const { send } = server()
  const upload = createVideoUploader(send, { getItem: unavailable, setItem: unavailable, removeItem: unavailable })
  await assert.rejects(upload('teacher', 'A', video(), ''), /response lost/)
  assert.equal((await upload('teacher', 'A', video(), '')).id, 1)
  await assert.rejects(upload('teacher', 'A', video(), ''), /response lost/)
  assert.equal((await upload('teacher', 'A', video(), '')).id, 2)
})

test('页面离开导致指纹计算取消时不会发送请求或留下重试键', async () => {
  const storage = tabStorage()
  const { send, keys } = server()
  const upload = createVideoUploader(send, storage)
  const controller = new AbortController()
  const result = upload('teacher', 'A', video(), '第一讲', controller.signal)
  controller.abort()
  await assert.rejects(result, { name: 'AbortError' })
  assert.equal(keys.length, 0)
  assert.equal(storage.entries.size, 0)
})

test('请求发出前已保存幂等键，迟到的旧回执不会删除下一次上传的键', async () => {
  const storage = tabStorage()
  const delayed = Promise.withResolvers()
  const started = Promise.withResolvers()
  const original = createVideoUploader(async (_course, _file, _title, _signal, key) => {
    started.resolve(key)
    return delayed.promise
  }, storage)
  const first = original('teacher', 'A', video(), '第一讲')
  const firstKey = await started.promise
  const keys = []
  const reloaded = createVideoUploader(async (_course, _file, _title, _signal, key) => {
    keys.push(key)
    if (keys.length === 2) throw new Error('response lost')
    return { id: 1 }
  }, storage)
  await reloaded('teacher', 'A', video(), '第一讲')
  assert.equal(keys[0], firstKey)
  await assert.rejects(reloaded('teacher', 'A', video(), '第一讲'), /response lost/)
  assert.notEqual(keys[1], firstKey)
  delayed.resolve({ id: 1 })
  await first
  assert.deepEqual([...storage.entries.values()], [keys[1]])
})
