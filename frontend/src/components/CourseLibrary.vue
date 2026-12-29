<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { CourseListItem } from '../api'
import { courseDate, newestFirst, roleLabel } from '../courseList'
import CourseCover from './CourseCover.vue'

const props = defineProps<{
  courses: CourseListItem[]
  hasLoaded: boolean
  loading: boolean
  refreshing: boolean
  error: string
  refreshError: string
  creating: boolean
  createError: string
  createdId: string | null
}>()
const emit = defineEmits<{
  open: [course: CourseListItem]
  retry: []
  'retry-refresh': []
  create: [title: string]
  'clear-error': []
}>()
const dialog = ref<HTMLDialogElement>()
const title = ref('')
const cards = ref<HTMLUListElement>()
const ordered = computed(() => newestFirst(props.courses, props.createdId))
const createdHere = ref(false)
const expanded = ref(new Set<string>())
const visibleError = computed(() => props.refreshError || props.error)

function toggleTitle(id: string) {
  if (expanded.value.has(id)) expanded.value.delete(id)
  else expanded.value.add(id)
}

function openDialog() {
  title.value = ''
  emit('clear-error')
  dialog.value?.showModal()
}

watch(() => props.createdId, async nextId => {
  createdHere.value = Boolean(nextId)
  if (!nextId) return
  dialog.value?.close()
  await nextTick()
  cards.value?.querySelector<HTMLElement>('[data-created]')?.focus()
})
</script>

<template>
  <header class="library-head">
    <h1 id="courses-title">我的课程</h1>
    <button class="primary" :disabled="loading || creating" aria-haspopup="dialog" @click="openDialog">
      <svg width="18" height="18" viewBox="0 0 20 20" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
        <path d="M10 3v14M3 10h14"/>
      </svg>
      新建课程
    </button>
  </header>

  <p v-if="loading" class="state" role="status">正在加载课程…</p>
  <div v-else-if="!hasLoaded && !courses.length && visibleError" class="error retry" role="alert">
    <span>{{ visibleError }}</span>
    <button class="link" type="button" :disabled="refreshing" @click="emit('retry')">重试</button>
  </div>
  <template v-else>
    <div v-if="visibleError" class="error retry retry-banner" role="alert">
      <span>{{ visibleError }}</span>
      <button class="link" type="button" :disabled="refreshing" @click="emit('retry-refresh')">
        {{ refreshing ? '正在刷新…' : '重试' }}
      </button>
    </div>
    <div v-if="!courses.length" class="blank" role="status">
      <svg viewBox="0 0 144 96" width="144" fill="var(--paper)" stroke="currentColor" stroke-width="2" aria-hidden="true">
        <ellipse cx="72" cy="82" rx="65" ry="8" fill="var(--surface)" stroke="none"/>
        <rect x="34" y="13" width="76" height="60" rx="8" transform="rotate(-12 72 43)" fill="var(--accent-soft)"/>
        <rect x="38" y="23" width="78" height="58" rx="8"/>
        <path d="M70 40l18 11-18 11z" fill="currentColor"/>
      </svg>
      <h2>暂无课程</h2>
      <p class="hint">教师可以新建课程。加入课程后，你就能在这里看到它。</p>
    </div>
    <ul v-else ref="cards" class="library">
      <li v-for="course in ordered" :key="course.id" tabindex="-1"
          :data-created="createdHere && course.id === createdId ? '' : undefined">
        <CourseCover :title="course.title" />
        <div class="details">
          <div class="name">
            <div>
              <h2 :class="{ abbreviated: course.title.length > 24 && !expanded.has(course.id) }">{{ course.title }}</h2>
              <button v-if="course.title.length > 24" class="link" type="button" :aria-expanded="expanded.has(course.id)"
                      @click="toggleTitle(course.id)">
                {{ expanded.has(course.id) ? '收起' : '查看完整课名' }}
              </button>
            </div>
            <span class="badge" :data-role="course.role">{{ roleLabel(course.role) }}</span>
          </div>
          <p class="hint">
            <span v-if="createdHere && course.id === createdId" role="status">新建成功</span>
            <time v-if="courseDate(course.createdAt)" :datetime="course.createdAt">{{ courseDate(course.createdAt) }} 创建</time>
          </p>
          <a v-if="course.role === 'student'" class="secondary" :href="'?course=' + encodeURIComponent(course.id)"
             :aria-label="'进入课程 ' + course.title">进入课程</a>
          <button v-else class="secondary" type="button" :aria-label="(course.role === 'teacher' ? '管理课程 ' : '查看视频 ') + course.title"
                  @click="emit('open', course)">
            {{ course.role === 'teacher' ? '管理课程' : '查看视频' }}
          </button>
        </div>
      </li>
    </ul>
  </template>

  <dialog ref="dialog" aria-labelledby="create-heading" @cancel="creating && $event.preventDefault()">
    <CourseCover title="" />
    <form :aria-busy="creating" @submit.prevent="!creating && title.trim() && emit('create', title.trim())">
      <h2 id="create-heading">新建课程</h2>
      <div class="field">
        <label for="new-course">课程名称</label>
        <input id="new-course" v-model="title" autofocus required maxlength="200" placeholder="例如：软件工程"
               :readonly="creating" @input="emit('clear-error')">
      </div>
      <p v-if="createError" class="error" role="alert">{{ createError }}</p>
      <div class="actions">
        <button type="button" class="secondary" :disabled="creating" @click="dialog?.close()">取消</button>
        <button class="primary" :disabled="creating || !title.trim()">{{ creating ? '创建中…' : '创建课程' }}</button>
      </div>
    </form>
  </dialog>
</template>

<style scoped>
.library-head, .retry, .name, .actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--s3);
}
.retry { flex-wrap: wrap; }
.retry-banner { margin-bottom: var(--s4); }
.library-head { margin-bottom: var(--s6); }
.library {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  list-style: none;
  padding: 0;
  gap: var(--s6);
}
li, dialog, .blank {
  background: var(--paper);
  border: var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow);
}
li { display: flex; flex-direction: column; overflow: hidden; }
li:hover, li:focus-within { border-color: var(--control-line); }
.details { padding: var(--s6); display: flex; flex-direction: column; flex: 1; }
.name { align-items: flex-start; }
.abbreviated { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.details p { margin: var(--s2) 0 var(--s6); }
.details p span { color: var(--success); margin-right: var(--s2); }
.details .secondary { margin-top: auto; color: var(--accent); text-decoration: none; }
.details .secondary:hover { background: var(--accent-soft); }
.details .secondary::after {
  content: '';
  width: 6px;
  height: 6px;
  transform: rotate(45deg);
  border: solid currentColor;
  border-width: 1.5px 1.5px 0 0;
}
.blank { text-align: center; padding: clamp(var(--s10), 10vh, 100px) var(--s6); }
.blank svg { color: var(--accent); }
.blank h2 { margin: var(--s5) 0 var(--s2); }
dialog { padding: 0; width: min(440px, 92vw); color: var(--ink); }
dialog::backdrop { background: color-mix(in srgb, var(--ink) 36%, transparent); }
dialog .cover { height: 72px; }
form { padding: var(--s6); display: grid; gap: var(--s5); }
.actions { justify-content: flex-end; }
@media (prefers-reduced-motion: no-preference) {
  dialog[open], .blank { animation: enter .22s ease-out; }
  @keyframes enter { from { opacity: 0; transform: translateY(var(--s3)); } }
}
@media (max-width: 960px) { .library { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 640px) {
  .library { grid-template-columns: minmax(0, 1fr); gap: var(--s4); }
  .details { padding: var(--s4); }
  li .cover { height: 92px; }
  .library-head h1 { font-size: var(--text-xl); }
}
</style>
