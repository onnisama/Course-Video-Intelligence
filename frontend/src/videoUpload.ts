import { sha256 } from '@noble/hashes/sha2.js'
import { bytesToHex } from '@noble/hashes/utils.js'
import type { uploadCourseVideo } from './api'
import type { UploadProgressEvent } from './uploadProgress'

type RetryStorage = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>
const CHUNK_BYTES = 4 * 1024 * 1024
const fileDigests = new WeakMap<File, Uint8Array>()

// 同一个文件重选后会得到新的 File 对象。分块读取全部内容，避免同名、同大小的视频误用回执。
async function fileDigest(
  file: File,
  signal?: AbortSignal,
  onProgress?: (event: UploadProgressEvent) => void,
): Promise<Uint8Array> {
  const cached = fileDigests.get(file)
  if (cached) {
    onProgress?.({ phase: 'hashing', loaded: file.size, total: file.size })
    return cached
  }

  // 按固定顺序汇总各块摘要。非安全上下文没有 SubtleCrypto，两条路径生成相同指纹。
  const hash = sha256.create()
  onProgress?.({ phase: 'hashing', loaded: 0, total: file.size })
  for (let start = 0; start < file.size; start += CHUNK_BYTES) {
    signal?.throwIfAborted()
    const end = Math.min(file.size, start + CHUNK_BYTES)
    const chunk = await file.slice(start, end).arrayBuffer()
    const part = crypto.subtle
      ? new Uint8Array(await crypto.subtle.digest('SHA-256', chunk))
      : sha256(new Uint8Array(chunk))
    hash.update(part)
    onProgress?.({ phase: 'hashing', loaded: end, total: file.size })
  }
  const digest = hash.digest()
  fileDigests.set(file, digest)
  return digest
}

function tabStorage(): RetryStorage | undefined {
  try {
    return globalThis.sessionStorage
  } catch {
    return undefined
  }
}

export function createVideoUploader(send: typeof uploadCourseVideo, storage = tabStorage()) {
  // 浏览器禁止存储或存储空间不足时，当前页面仍能重试。
  const pending = new Map<string, string>()

  function keyFor(id: string): string {
    const current = pending.get(id)
    if (current) return current

    let key: string | null = null
    try {
      key = storage?.getItem(id) ?? null
    } catch { /* 继续使用内存 */ }
    if (!key || !/^[0-9a-f]{32}$/.test(key)) {
      key = bytesToHex(crypto.getRandomValues(new Uint8Array(16)))
      // 在发出 POST 前保存，刷新时即使尚未收到响应也能复用原键。
      try {
        storage?.setItem(id, key)
      } catch { /* 继续使用内存 */ }
    }
    pending.set(id, key)
    return key
  }

  return async function upload(
    userId: string,
    courseId: string,
    file: File,
    title: string,
    signal?: AbortSignal,
    onProgress?: (event: UploadProgressEvent) => void,
  ) {
    const normalizedTitle = title.trim()
    const content = await fileDigest(file, signal, onProgress)
    signal?.throwIfAborted()
    const scope = JSON.stringify([userId, courseId, file.name, normalizedTitle || file.name])
    const digest = sha256.create().update(new TextEncoder().encode(scope)).update(content).digest()
    const id = `cvi:video-upload:v1:${bytesToHex(digest)}`
    const key = keyFor(id)
    const receipt = onProgress
      ? await send(courseId, file, normalizedTitle, signal, key, (loaded, total) => {
          onProgress({ phase: 'uploading', loaded, total })
        })
      : await send(courseId, file, normalizedTitle, signal, key)
    signal?.throwIfAborted()

    // 只清除已确认的那一次上传，避免迟到的响应清除新上传的键。
    if (pending.get(id) === key) pending.delete(id)
    try {
      if (storage?.getItem(id) === key) storage.removeItem(id)
    } catch { /* 存储不可用时仍返回成功回执 */ }
    return receipt
  }
}
