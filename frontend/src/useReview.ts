import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { ApiError, videoTransport, type CourseVideo } from './api'
import { chronological, entryId, reviewApi, type Entry, type Kind, type Manuscript } from './reviewApi'
import { changes, draftOf, validateDraft, type Draft } from './review'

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
  const reconcile = ref(false)
  const published = computed(() => book.value?.video.video_status === 'published')
  const current = computed(() => original.value && rows.value.find(row => entryId(row) === entryId(original.value!)))
  const invalid = computed(() => original.value && draft.value && book.value
    ? validateDraft(original.value, draft.value, book.value.video.duration_seconds) : '')
  const dirty = computed(() => !!original.value && !!draft.value &&
    JSON.stringify(draft.value) !== JSON.stringify(draftOf(original.value)))
  const pending = computed(() => original.value && draft.value && !invalid.value
    ? changes(original.value, draft.value, false) : null)
  const busy = computed(() => loading.value || saving.value)
  const locked = computed(() => busy.value || reconcile.value)
  const canLeave = () => !saving.value && (!dirty.value || window.confirm('有未保存的修改，放弃修改并离开吗？'))

  function clearEditor() {
    original.value = draft.value = undefined
  }

  function edit(item: Entry) {
    if (locked.value || !canLeave()) return
    original.value = item
    draft.value = draftOf(item)
    selected.value = []
    message.value = error.value = ''
  }

  function handleFailure(reason: unknown, writing: boolean) {
    if (signal.aborted) return
    const e = reason instanceof ApiError ? reason : undefined
    if (e?.status === 401 || e?.status === 403 || e?.code === 'VIDEO_NOT_FOUND') {
      controller.abort()
      clearEditor()
      book.value = undefined
      leave(e.status === 401 ? 'expired' : e.status === 403 ? 'denied' : 'missing')
      return
    }
    reconcile.value = writing || !!book.value
    if (e?.status === 422) {
      reconcile.value = false
      const duration = e.detail.video_duration_seconds
      error.value = typeof duration === 'number' ? `时间范围无效，视频时长为 ${duration} 秒。` : '请检查填写内容及所选条目。'
    } else if (e?.code === 'CONTENT_NOT_READY') {
      error.value = '尚无可审核的生成结果。'
    } else if (e?.code === 'CONTENT_NOT_CONFIRMED') {
      const counts = e.detail.unconfirmed as Manuscript['unconfirmed'] | undefined
      if (book.value && counts) book.value.unconfirmed = counts
      error.value = '仍有未确认的内容，请刷新后检查。'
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

  async function refresh() {
    if (busy.value) return
    loading.value = true
    error.value = message.value = ''
    selected.value = []
    try {
      const result = await api.load(signal)
      if (signal.aborted) return
      book.value = result
      reconcile.value = false
      if (original.value && !current.value) {
        clearEditor()
        error.value = '原条目已不存在。'
      } else if (original.value && current.value && original.value.version !== current.value.version) {
        reconcile.value = true
        error.value = '版本已变化，请对照最新内容后重新编辑。'
      } else if (original.value) message.value = '已读取最新审核稿，保留了本地输入。'
    } catch (e) {
      handleFailure(e, false)
    } finally {
      loading.value = false
    }
  }

  function startLatest() {
    const latest = current.value
    if (!latest || busy.value || !canLeave()) return
    clearEditor()
    reconcile.value = false
    edit(latest)
  }

  async function write(action: (data: Manuscript) => Promise<string>) {
    if (locked.value || !book.value) return
    saving.value = true
    error.value = message.value = ''
    try {
      const feedback = await action(book.value)
      if (!signal.aborted) {
        message.value = feedback
        selected.value = []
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
      reconcile.value = result.content_version !== data.video.content_version + 1
      data.video.content_version = result.content_version
      data.video.video_status = result.video_status
      data.unconfirmed = result.unconfirmed
      clearEditor()
      return `保存成功 · 第 ${updated.version} 版${result.access_suspended ? '，已暂停学生访问' : ''}` +
        (reconcile.value ? '。其他内容已变化，请刷新。' : '')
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
  onMounted(() => {
    window.addEventListener('beforeunload', beforeUnload)
    void refresh()
  })
  onBeforeUnmount(() => {
    controller.abort()
    window.removeEventListener('beforeunload', beforeUnload)
  })
  return {
    book, preview: api.preview, kind, rows, selected, original, draft, current, dirty, invalid, pending,
    loading, saving, busy, locked, message, error, published, canLeave, refresh, edit, startLatest, clearEditor,
    save, confirmItems, submit, publish,
  }
}
