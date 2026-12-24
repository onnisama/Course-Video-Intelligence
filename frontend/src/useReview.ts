import { computed, ref, shallowRef } from 'vue'
import { ApiError, videoTransport, type CourseVideo } from './api.ts'
import { chronological, entryId, reviewApi, type Entry, type Kind, type Manuscript } from './reviewApi.ts'
import { changes, draftOf, validateDraft, type Draft } from './review.ts'

function isCounts(value: unknown): value is Manuscript['unconfirmed'] {
  if (!value || typeof value !== 'object') return false
  const counts = value as Record<string, unknown>
  return [counts.subtitle_segment, counts.chapter].every(n => typeof n === 'number' && Number.isSafeInteger(n) && n >= 0)
}

export function useReview(video: CourseVideo, teacher: () => boolean, leave: (reason: 'expired' | 'denied' | 'missing') => void) {
  const api = reviewApi(videoTransport(video), video.id)
  const controller = new AbortController()
  const { signal } = controller
  const book = ref<Manuscript>()
  const kind = ref<Kind>('subtitle_segment')
  const rows = computed<Entry[]>(() => (kind.value === 'subtitle_segment' ? book.value?.subtitles : book.value?.chapters) ?? [])
  const selected = ref<string[]>([])
  const original = shallowRef<Entry>()
  const draft = ref<Draft>()
  const loading = ref(false)
  const saving = ref(false)
  const message = ref('')
  const error = ref('')
  // 写入结果不明时整稿必须重读。已重读的稿件只需防止旧副本覆盖新版本。
  const needsReload = ref(false)
  const historyStale = ref(false)
  let revisionRequest = 0
  const published = computed(() => book.value?.video.video_status === 'published')
  const current = computed(() => original.value && rows.value.find(row => entryId(row) === entryId(original.value!)))
  const invalid = computed(() => original.value && draft.value && book.value
    ? validateDraft(original.value, draft.value, book.value.video.duration_seconds) : '')
  const conflict = computed(() => !!original.value && !!current.value && current.value.version !== original.value.version)
  const pending = computed(() => original.value && draft.value && !invalid.value
    ? changes(original.value, draft.value, false) : null)
  const busy = computed(() => loading.value || saving.value)
  const dirty = computed(() => !!pending.value || (!!invalid.value && !!original.value && !!draft.value &&
    JSON.stringify(draft.value) !== JSON.stringify(draftOf(original.value))))
  const locked = computed(() => busy.value || needsReload.value || conflict.value)
  const canLeave = () => !saving.value && (!dirty.value || window.confirm('有未保存的修改，放弃修改并离开吗？'))

  function clearEditor() {
    if (original.value && !needsReload.value) error.value = message.value = ''
    original.value = draft.value = undefined
  }

  function switchTo(next: Kind) {
    if (kind.value === next || !canLeave()) return
    clearEditor()
    selected.value = []
    kind.value = next
  }

  function edit(item: Entry) {
    if (original.value && entryId(original.value) === entryId(item)) return
    const row = rows.value.find(row => entryId(row) === entryId(item))
    if (!row || locked.value || !canLeave()) return
    original.value = row
    draft.value = draftOf(row)
    selected.value = []
    message.value = error.value = ''
  }

  function handleFailure(reason: unknown, writing: boolean) {
    if (signal.aborted) return
    const e = reason instanceof ApiError ? reason : undefined
    if (e?.status === 403 && e.code === 'ORIGIN_FORBIDDEN') {
      error.value = '请求来源校验失败，已停止提交。请保留修改并从系统入口重新打开页面。'
      return
    }
    if (e?.status === 401 || e?.status === 403 || e?.code === 'VIDEO_NOT_FOUND') {
      controller.abort()
      clearEditor()
      book.value = undefined
      leave(e.status === 401 ? 'expired' : e.status === 403 ? 'denied' : 'missing')
      return
    }
    if (writing && e?.status !== 422) needsReload.value = true
    if (e?.status === 422) {
      const duration = e.detail.video_duration_seconds
      error.value = typeof duration === 'number' ? `时间范围无效，视频时长为 ${duration} 秒。` : '请检查填写内容及所选条目。'
    } else if (e?.code === 'CONTENT_NOT_READY') {
      error.value = '尚无可审核的生成结果。'
    } else if (e?.code === 'CONTENT_NOT_CONFIRMED') {
      const counts = e.detail.unconfirmed
      if (book.value && isCounts(counts)) {
        book.value.unconfirmed = counts
        error.value = `尚有字幕 ${counts.subtitle_segment} 句、章节 ${counts.chapter} 个未确认，请刷新后检查。`
      } else error.value = '仍有未确认的内容，请刷新后检查。'
    } else if (e?.code === 'CONTENT_CONFLICT') {
      error.value = '内容已被其他人修改，请刷新后核对再提交。已保留你的输入。'
    } else if (e?.code === 'VIDEO_ALREADY_PUBLISHED' || e?.code === 'ACCESS_SUSPENSION_NOT_ACKNOWLEDGED') {
      error.value = '当前视频已发布。请刷新后核对，修改将暂停学生访问。'
    } else if (e?.status === 404) {
      error.value = writing ? '目标已不存在，请刷新审核稿。' : '审核稿暂不可用，请稍后重新读取。'
    } else {
      error.value = writing ? '提交结果待核对，请先刷新审核稿。' : '读取审核稿失败，请重试。'
    }
  }

  // 补读记录或媒体报错时只复核访问权限，读失败不应改变正文、选择和编辑锁。
  async function checkAccess(syncHistory = false) {
    const request = revisionRequest
    try {
      const page = await api.summary(signal)
      if (signal.aborted || !syncHistory || request !== revisionRequest || !book.value) return
      book.value.revisions = page.revisions
      historyStale.value = false
    } catch (e) {
      if (e instanceof ApiError && (e.status === 401 || e.status === 403 || e.code === 'VIDEO_NOT_FOUND'))
        handleFailure(e, false)
    }
  }

  async function refresh() {
    if (busy.value) return
    revisionRequest++
    loading.value = true
    error.value = message.value = ''
    selected.value = []
    try {
      const result = await api.load(signal)
      if (signal.aborted) return
      book.value = result
      needsReload.value = historyStale.value = false
      if (original.value && !current.value) {
        clearEditor()
        error.value = '原条目已不存在。'
      } else if (conflict.value) {
        error.value = '版本已变化，请对照最新内容后重新编辑。'
      } else if (original.value && current.value) {
        original.value = current.value
        message.value = '已读取最新审核稿，保留了本地输入。'
      }
    } catch (e) {
      handleFailure(e, false)
    } finally {
      loading.value = false
    }
  }

  function startLatest() {
    const latest = current.value
    if (!latest || busy.value || needsReload.value || !canLeave()) return
    clearEditor()
    edit(latest)
  }

  async function write(action: (data: Manuscript) => Promise<string>) {
    if (locked.value || !book.value) return
    revisionRequest++
    saving.value = true
    error.value = message.value = ''
    try {
      const feedback = await action(book.value)
      if (!signal.aborted) {
        message.value = feedback
        selected.value = []
        historyStale.value = true
        void checkAccess(true)
      }
    } catch (e) {
      handleFailure(e, true)
    } finally {
      saving.value = false
    }
  }

  async function save() {
    const item = original.value
    const input = draft.value
    if (!item || !input || !pending.value || locked.value) return
    if (published.value && !window.confirm('修改将暂停学生访问。重新确认并发布后才能恢复，确定保存吗？')) return
    const body = changes(item, input, published.value)!
    await write(async data => {
      const result = 'segment_id' in item
        ? await api.subtitle(item.segment_id, body, signal)
        : await api.chapter(item.chapter_id, body, signal)
      signal.throwIfAborted()
      const updated = 'segment' in result ? result.segment : result.chapter
      if (entryId(updated) !== entryId(item) || updated.version !== item.version + 1) throw new Error('请核对版本')
      if ('segment_id' in updated) {
        data.subtitles = chronological(data.subtitles.map(row => row.segment_id === updated.segment_id ? updated : row))
      } else {
        data.chapters = chronological(data.chapters.map(row => row.chapter_id === updated.chapter_id ? updated : row))
      }
      // 其他审核人可能同时修订了别的条目，不能用旧列表确认全片。
      needsReload.value = result.content_version !== data.video.content_version + 1
      data.video.content_version = result.content_version
      data.video.video_status = result.video_status
      data.unconfirmed = result.unconfirmed
      clearEditor()
      return `保存成功 · ${'segment_id' in updated ? '本句' : '本章'}第 ${updated.version} 版${result.access_suspended ? '，已暂停学生访问' : ''}` +
        (needsReload.value ? '。其他内容已变化，请刷新。' : '')
    })
  }

  function confirmItems(all: boolean) {
    if (published.value || original.value || locked.value || !book.value) return
    const ids = new Set(selected.value)
    const targets = rows.value.filter(item => ids.has(entryId(item)))
    if (all && !window.confirm(`确认本视频全部${kind.value === 'chapter' ? '章节' : '字幕'}（含所有分页）吗？`)) return
    if (!all && (!targets.length || targets.length > 200)) return
    return write(async data => {
      const result = await api.confirm(all
        ? { target_type: kind.value, confirm_all: true, expected_content_version: data.video.content_version }
        : { target_type: kind.value, targets: targets.map(row => ({ id: entryId(row), expected_version: row.version })) }, signal)
      signal.throwIfAborted()
      for (const row of all ? rows.value : targets) row.confirmation = 'confirmed'
      data.unconfirmed = result.unconfirmed
      return `本次已确认 ${result.confirmed_count} 项。`
    })
  }

  function submit() {
    if (published.value || original.value || teacher()) return
    return write(async data => {
      const result = await api.submit(signal)
      signal.throwIfAborted()
      data.last_submission = result
      data.unconfirmed = result.unconfirmed
      return '已提交审核，视频保持待审核。'
    })
  }

  function publish() {
    if (!teacher() || published.value || original.value || locked.value || !window.confirm('确定发布并开放学生访问吗？')) return
    return write(async data => {
      const result = await api.publish(signal)
      signal.throwIfAborted()
      data.video.video_status = result.video_status
      data.video.published_at = result.published_at
      return '发布成功，学生可以访问。'
    })
  }

  function beforeUnload(event: BeforeUnloadEvent) {
    if (!dirty.value && !saving.value) return
    event.preventDefault()
    event.returnValue = true
  }
  return {
    beforeUnload, dispose: () => controller.abort(), checkAccess, historyStale, switchTo,
    book, preview: api.preview, kind, rows, selected, original, draft, current, dirty, invalid, pending,
    loading, saving, busy, locked, message, error, published, canLeave, refresh, edit, startLatest, clearEditor,
    save, confirmItems, submit, publish,
  }
}
