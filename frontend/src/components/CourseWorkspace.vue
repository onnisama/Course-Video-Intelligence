<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { listCourseFeedback, type CourseListItem, type CourseVideo, type FeedbackTargetType } from '../api'
import { useCourseTabs } from '../courseTabs'
import CourseVideos from '../CourseVideos.vue'
import CourseFeedbackPanel from './CourseFeedbackPanel.vue'
import CourseMembersPanel from './CourseMembersPanel.vue'

const props = defineProps<{ course: CourseListItem; userId: string; roleJustChecked: boolean }>()
const emit = defineEmits<{
  sessionExpired: []
  accessDenied: []
  review: [video: CourseVideo, focus?: { targetType: FeedbackTargetType; targetId: string }]
  videosLoaded: [items: CourseVideo[]]
}>()
const teacher = computed(() => props.course.role === 'teacher')
const { tabs, active, feedbackVisited, membersVisited, uploadOpen, select, navigate, toggleUpload } = useCourseTabs(
  props.course.role === 'teacher',
)
const videos = ref<InstanceType<typeof CourseVideos>>()
const feedbackPanel = ref<InstanceType<typeof CourseFeedbackPanel>>()
const uploadButton = ref<HTMLButtonElement>()
const preloadedPendingTotal = ref<number | null>(null)
const copiedLink = ref<'idle' | 'copied' | 'failed'>('idle')
let copyTimer: ReturnType<typeof setTimeout> | undefined
let pendingBadgeTicket = 0
const feedbackBadgeCount = computed(() => {
  if (feedbackPanel.value && !feedbackPanel.value.pendingTotalStale && feedbackPanel.value.pendingTotal != null) {
    return feedbackPanel.value.pendingTotal
  }
  return preloadedPendingTotal.value
})
const showingUpload = computed(() => active.value === 'videos' && uploadOpen.value)
const heading = ref<HTMLHeadingElement>()
const expandedTitle = ref(false)
const clippedTitle = ref(false)

async function preloadFeedbackCount(courseId: string) {
  const ticket = ++pendingBadgeTicket
  preloadedPendingTotal.value = null
  try {
    const result = await listCourseFeedback(courseId, { status: 'pending', page: 1, pageSize: 1 })
    if (ticket !== pendingBadgeTicket) return
    preloadedPendingTotal.value = result.pendingTotal
  } catch {
    // 预拉角标失败不影响主界面，待用户主动打开反馈页签时展示完整状态
  }
}

async function copyStudentLink() {
  const url = `${window.location.origin}${window.location.pathname}?course=${encodeURIComponent(props.course.id)}`
  if (copyTimer) clearTimeout(copyTimer)
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(url)
      copiedLink.value = 'copied'
    } else {
      window.prompt('复制以下链接发给学生：', url)
      copiedLink.value = 'idle'
      return
    }
  } catch {
    window.prompt('自动复制失败，请手动复制学生链接：', url)
    copiedLink.value = 'failed'
  }
  copyTimer = setTimeout(() => {
    copiedLink.value = 'idle'
    copyTimer = undefined
  }, 2200)
}

function measureTitle() {
  const el = heading.value
  clippedTitle.value = !!el && el.scrollHeight > el.clientHeight
}

const observer = new ResizeObserver(measureTitle)
onMounted(() => {
  if (heading.value) observer.observe(heading.value)
  void preloadFeedbackCount(props.course.id)
})
onBeforeUnmount(() => {
  pendingBadgeTicket++
  if (copyTimer) clearTimeout(copyTimer)
  observer.disconnect()
})
watch(() => props.course.id, (courseId) => {
  void preloadFeedbackCount(courseId)
})
watch(() => props.course.title, async () => {
  expandedTitle.value = false
  await nextTick()
  measureTitle()
})

function moveTab(event: KeyboardEvent) {
  if (event.altKey || event.ctrlKey || event.metaKey || !navigate(event.key)) return
  event.preventDefault()
  document.getElementById('course-tab-' + active.value)?.focus()
}

async function showUpload() {
  toggleUpload()
  await nextTick()
  if (showingUpload.value) videos.value?.focusUpload()
}

function closeUpload() {
  uploadOpen.value = false
  uploadButton.value?.focus()
}

function canLeave() {
  return !videos.value?.uploading || window.confirm('视频正在上传，离开课程可能中断上传。确定离开吗？')
}

defineExpose({ canLeave, getVideos: () => videos.value?.videos ?? [] })
</script>

<template>
  <header class="course-head">
    <div class="course-title">
      <h1 id="courses-title" ref="heading" :class="{ abbreviated: !expandedTitle }">{{ course.title }}</h1>
      <button v-if="clippedTitle || expandedTitle" type="button" class="link" aria-controls="courses-title"
              :aria-expanded="expandedTitle" @click="expandedTitle = !expandedTitle">
        {{ expandedTitle ? '收起' : '查看完整课名' }}
      </button>
    </div>
    <div v-if="teacher" class="head-actions">
      <button type="button" class="secondary copy-link-btn" :title="'复制学生课程入口链接'" @click="copyStudentLink">
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"
             stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/>
          <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>
        </svg>
        {{ copiedLink === 'copied' ? '已复制学生链接' : '复制学生链接' }}
      </button>
      <button v-if="!videos?.accessDenied" ref="uploadButton" class="primary" type="button"
              aria-controls="course-upload" :aria-expanded="showingUpload" @click="showUpload">
        <svg width="18" height="18" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2" fill="none"
             stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path v-if="showingUpload" d="m6 15 6-6 6 6"/>
          <path v-else d="M12 15V3m-5 5 5-5 5 5M4 14v5a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-5"/>
        </svg>
        {{ showingUpload ? '收起上传' : videos?.uploading ? '正在上传…' : '上传视频' }}
      </button>
    </div>
  </header>

  <div class="course-nav">
    <div class="tabs" role="tablist" aria-label="课程管理" @keydown="moveTab">
      <button v-for="tab in tabs" :id="'course-tab-' + tab.id" :key="tab.id"
              type="button" role="tab" class="link course-tab" :aria-controls="'course-' + tab.id"
              :aria-selected="active === tab.id" :tabindex="active === tab.id ? 0 : -1" @click="select(tab.id)">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"
             stroke-linejoin="round" stroke-linecap="round" aria-hidden="true">
          <path v-if="tab.id === 'videos'" d="M5 4h14a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Zm5 4.5v7l5.5-3.5Z"/>
          <path v-else-if="tab.id === 'feedback'" d="M4 5h16a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H9l-5 3v-3H4a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2Zm8 4v3m0 3h.01"/>
          <path v-else-if="tab.id === 'members'" d="M2 20v-1a5 5 0 0 1 5-5h4a5 5 0 0 1 5 5v1M9 4a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7Zm7 0a3.5 3.5 0 0 1 0 7m2 3a5 5 0 0 1 4 5v1"/>
          <path v-else d="M4 7h4m5 0h7M4 17h8m5 0h3M8 7a2.5 2.5 0 1 0 5 0 2.5 2.5 0 0 0-5 0Zm4 10a2.5 2.5 0 1 0 5 0 2.5 2.5 0 0 0-5 0Z"/>
        </svg>
        {{ tab.label }}
        <span v-if="tab.id === 'videos' && videos?.count != null" class="count">{{ videos.count }}</span>
        <span v-else-if="tab.id === 'feedback' && feedbackBadgeCount != null" class="count" :class="{ 'count-alert': feedbackBadgeCount > 0 }">{{ feedbackBadgeCount }}</span>
      </button>
    </div>
    <button v-if="active === 'videos'" type="button" class="link refresh-list"
            :disabled="!videos || videos.loading || videos.uploading" @click="videos?.refreshVideos()">
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
           stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <path d="M20 4v6h-6M4 20v-6h6M4.6 9A8 8 0 0 1 20 10M4 14a8 8 0 0 0 15.4 1"/>
      </svg>
      {{ videos?.loading ? '刷新中…' : '刷新列表' }}
    </button>
    <button v-else-if="active === 'feedback'" type="button" class="link refresh-list"
            :disabled="!feedbackPanel || feedbackPanel.loading || feedbackPanel.refreshing"
            @click="feedbackPanel?.refresh()">
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
           stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <path d="M20 4v6h-6M4 20v-6h6M4.6 9A8 8 0 0 1 20 10M4 14a8 8 0 0 0 15.4 1"/>
      </svg>
      {{ feedbackPanel?.loading || feedbackPanel?.refreshing ? '刷新中…' : '刷新列表' }}
    </button>
  </div>
  <slot name="notice" />
  <p v-if="teacher && active !== 'videos' && videos?.uploadNotice" class="upload-notice"
     :role="videos.uploadError ? 'alert' : 'status'" :class="{ error: videos.uploadError }">
    {{ videos.uploadNotice }}
    <button type="button" class="link" @click="select('videos')">查看视频</button>
  </p>

  <!-- 同一课程内切换页签时保持上传请求、反馈状态和成员表单挂载。 -->
  <div v-show="active === 'videos'" id="course-videos" role="tabpanel" aria-labelledby="course-tab-videos">
    <CourseVideos ref="videos" v-model:upload-open="uploadOpen" :user-id="userId" :course-id="course.id"
                  :can-upload="teacher" :role-just-checked="roleJustChecked"
                  @close-upload="closeUpload" @review="emit('review', $event)"
                  @videos-loaded="emit('videosLoaded', $event)"
                  @session-expired="emit('sessionExpired')" @access-denied="emit('accessDenied')" />
  </div>
  <div v-show="active === 'feedback'" id="course-feedback" role="tabpanel" aria-labelledby="course-tab-feedback">
    <CourseFeedbackPanel v-if="feedbackVisited" ref="feedbackPanel" :course-id="course.id"
                         :videos="videos?.videos ?? []" :role-just-checked="roleJustChecked"
                         @review="(video, focus) => emit('review', video, focus)" @session-expired="emit('sessionExpired')"
                         @access-denied="emit('accessDenied')" />
  </div>
  <template v-if="teacher">
    <div v-show="active === 'members'" id="course-members" role="tabpanel" aria-labelledby="course-tab-members">
      <CourseMembersPanel v-if="membersVisited" :course-id="course.id" />
    </div>
    <div v-show="active === 'settings'" id="course-settings" role="tabpanel" aria-labelledby="course-tab-settings">
      <slot name="settings" />
    </div>
  </template>
</template>

<style scoped>
.course-head, .course-nav, .tabs, .course-tab, .refresh-list, .upload-notice {
  display: flex; align-items: center; gap: var(--s2);
}
.course-head, .course-nav { justify-content: space-between; gap: var(--s4); }
.course-head { margin-bottom: var(--s4); flex-wrap: wrap; }
.head-actions { display: flex; align-items: center; gap: var(--s2); flex-wrap: wrap; }
.copy-link-btn { font-size: var(--text-sm); }
.course-title { min-width: 0; }
.abbreviated { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.course-nav { border-bottom: 1px solid var(--rule); margin-bottom: var(--s5); }
.course-nav h2 { font-size: var(--text-base); padding-block: var(--s3); }
.tabs { gap: var(--s6); }
.course-tab, .refresh-list {
  color: var(--muted);
  white-space: nowrap;
  min-height: var(--control-height);
  transition: color var(--dur-fast) var(--ease-out);
}
.course-tab { min-height: 46px; position: relative; font-size: var(--text-sm); font-weight: 600; }
.course-tab[aria-selected="true"], .course-tab:hover, .refresh-list:hover {
  color: var(--ink); text-decoration: none;
}
.course-tab[aria-selected="true"] { color: var(--accent); }
.course-tab[aria-selected="true"]::after {
  content: ''; position: absolute; inset: auto 0 -1px; height: 2px; background: var(--accent);
  border-radius: 2px 2px 0 0;
}
.count {
  display: inline-block; padding: 1px 7px; color: var(--muted); background: var(--surface);
  border-radius: var(--pill); font-size: 0.72rem; font-weight: 600; font-variant-numeric: tabular-nums;
}
[aria-selected="true"] .count { background: var(--accent-soft); color: var(--accent); }
.count-alert { background: var(--amber-soft); color: var(--warning); }
[aria-selected="true"] .count-alert { background: var(--amber-soft); color: var(--warning); }
.upload-notice { flex-wrap: wrap; margin-bottom: var(--s4); overflow-wrap: anywhere; font-size: var(--text-sm); }
@media (max-width: 640px) {
  .course-head { gap: var(--s2); margin-bottom: var(--s2); }
  h1 { font-size: var(--text-xl); }
  .course-head button { padding-inline: var(--s3); }
  .course-nav { flex-wrap: wrap; gap: var(--s1) var(--s2); margin-bottom: var(--s4); }
  .tabs { gap: var(--s4); flex-wrap: wrap; }
  .course-tab, .refresh-list { font-size: var(--text-sm); gap: var(--s1); }
  .course-tab svg { display: none; }
}
@media (max-width: 360px) {
  .tabs { gap: var(--s3); }
  .refresh-list svg, .course-head svg { display: none; }
}
</style>
