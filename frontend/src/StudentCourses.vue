<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

import {
  ApiError,
  getCourseDetail,
  listPublishedVideos,
  publishedVideoPlaybackUrl,
  type CourseListItem,
  type PublishedCourseVideo,
} from './api'

const props = defineProps<{ courseId: string }>()
const emit = defineEmits<{ 'session-expired': []; verified: [value: boolean] }>()

type CourseView =
  | { kind: 'loading' | 'unavailable' | 'error' }
  | { kind: 'course'; course: CourseListItem; videos: PublishedCourseVideo[] | null; videoError?: boolean }

const view = ref<CourseView>({ kind: 'loading' })
const selectedVideo = ref<PublishedCourseVideo | null>(null)
const playbackFailed = ref(false)
const player = ref<HTMLVideoElement | null>(null)
const requests = new AbortController()

const playbackUrl = computed(() => view.value.kind === 'course' && selectedVideo.value
  ? publishedVideoPlaybackUrl(view.value.course.id, selectedVideo.value.id)
  : null)

async function loadCourse(): Promise<void> {
  emit('verified', false)
  view.value = { kind: 'loading' }
  selectedVideo.value = null
  playbackFailed.value = false
  let course: CourseListItem | undefined

  try {
    const detail = await getCourseDetail(props.courseId, requests.signal)
    if (detail.role !== 'student') {
      view.value = { kind: 'unavailable' }
      return
    }

    emit('verified', true)
    course = detail
    view.value = { kind: 'course', course, videos: null }
    const videos = await listPublishedVideos(course.id, requests.signal)
    view.value = { kind: 'course', course, videos }
  } catch (error) {
    if (requests.signal.aborted) return
    if (error instanceof ApiError && error.status === 401) {
      emit('session-expired')
    } else if (error instanceof ApiError && (error.status === 403 || (!course && error.status === 422))) {
      emit('verified', false)
      view.value = { kind: 'unavailable' }
    } else if (course) {
      view.value = { kind: 'course', course, videos: null, videoError: true }
    } else {
      view.value = { kind: 'error' }
    }
  }
}

async function selectVideo(video: PublishedCourseVideo): Promise<void> {
  selectedVideo.value = video
  playbackFailed.value = false
  await nextTick()
  player.value?.focus()
}

function formatDuration(seconds: number): string {
  const wholeSeconds = Math.floor(seconds)
  return `${Math.floor(wholeSeconds / 60)}:${String(wholeSeconds % 60).padStart(2, '0')}`
}

onMounted(loadCourse)
onBeforeUnmount(() => requests.abort())
</script>

<template>
  <section class="courses" aria-labelledby="student-course-title">
    <a class="link back" href="./">返回我的课程</a>
    <h1 id="student-course-title">{{ view.kind === 'course' ? view.course.title : '课程视频' }}</h1>

    <p v-if="view.kind === 'loading'" role="status">正在加载课程…</p>
    <p v-else-if="view.kind === 'unavailable'" role="alert">此课程当前不可访问。</p>
    <div v-else-if="view.kind === 'error'">
      <p role="alert">暂时无法加载课程。</p>
      <button class="secondary compact" type="button" @click="loadCourse">重试</button>
    </div>
    <template v-else-if="view.kind === 'course'">
      <h3>已发布视频</h3>
      <div v-if="view.videoError">
        <p role="alert">课程视频暂不可用。</p>
        <button class="secondary compact" type="button" @click="loadCourse">重试</button>
      </div>
      <p v-else-if="view.videos === null" role="status">正在加载已发布视频…</p>
      <p v-else-if="view.videos.length === 0">这门课程还没有已发布的视频。</p>
      <ul v-else class="course-list">
        <li v-for="video in view.videos" :key="video.id" class="course-item">
          <span class="course-title">{{ video.title }}</span>
          <span v-if="video.durationSeconds !== null" class="duration">{{ formatDuration(video.durationSeconds) }}</span>
          <button class="link" type="button" :aria-label="`播放 ${video.title}`"
                  :disabled="selectedVideo?.id === video.id" @click="selectVideo(video)">
            播放
          </button>
        </li>
      </ul>

      <section v-if="selectedVideo && playbackUrl" class="player" aria-labelledby="student-video-title">
        <h3 id="student-video-title">{{ selectedVideo.title }}</h3>
        <video :key="playbackUrl" ref="player" :src="playbackUrl" controls autoplay playsinline preload="metadata"
               aria-labelledby="student-video-title" @error="playbackFailed = true" />
        <div v-if="playbackFailed">
          <p role="alert">这段视频暂时无法播放。</p>
          <button class="secondary compact" type="button" @click="loadCourse">重新检查课程视频</button>
        </div>
      </section>
    </template>
  </section>
</template>

<style scoped>
.back { display: inline-block; margin-bottom: 1rem; }
h1 { margin: 0 0 1.25rem; overflow-wrap: anywhere; }
h3 { margin: .8rem 0; }
.duration { color: var(--muted); font-variant-numeric: tabular-nums; }
.player { margin-top: 1.5rem; }
video { display: block; width: 100%; max-width: 56rem; background: var(--ink); border-radius: var(--radius); }
</style>
