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
const preferPrimaryCreate = computed(() => (
  !props.hasLoaded ||
  props.courses.length === 0 ||
  props.courses.some(course => course.role === 'teacher')
))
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
    <div class="library-heading">
      <h1 id="courses-title">我的课程</h1>
      <p v-if="!loading && courses.length" class="library-sub tabular">共 {{ courses.length }} 门课程</p>
    </div>
    <button :class="preferPrimaryCreate ? 'primary' : 'secondary'" :disabled="loading || creating" aria-haspopup="dialog" @click="openDialog">
      <svg width="16" height="16" viewBox="0 0 20 20" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true">
        <path d="M10 3.5v13M3.5 10h13"/>
      </svg>
      新建课程
    </button>
  </header>

  <div v-if="loading" class="library skeleton-grid" role="status" aria-label="正在加载课程">
    <div v-for="n in 3" :key="n" class="skeleton-card" aria-hidden="true">
      <div class="skeleton sk-cover"></div>
      <div class="sk-body">
        <div class="skeleton sk-title"></div>
        <div class="skeleton sk-meta"></div>
        <div class="skeleton sk-btn"></div>
      </div>
    </div>
  </div>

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
      <span class="blank-icon" aria-hidden="true">
        <svg viewBox="0 0 48 48" width="44" height="44" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
          <rect x="6" y="10" width="36" height="26" rx="5" />
          <path d="M21 19l9 4-9 4v-8Z" fill="currentColor" stroke="none" />
          <path d="M14 40h20" />
        </svg>
      </span>
      <h2>暂无课程</h2>
      <p class="hint">教师可以新建课程；加入课程后，你就能在这里看到并进入学习。</p>
    </div>
    <ul v-else ref="cards" class="library">
      <li v-for="course in ordered" :key="course.id" class="course-card" tabindex="-1"
          :data-created="createdHere && course.id === createdId ? '' : undefined">
        <CourseCover :title="course.title">
          <span class="badge role-float" :data-role="course.role">{{ roleLabel(course.role) }}</span>
        </CourseCover>
        <div class="details">
          <div class="name">
            <div class="name-block">
              <h2 :class="{ abbreviated: course.title.length > 24 && !expanded.has(course.id) }">{{ course.title }}</h2>
              <button v-if="course.title.length > 24" class="link expand-btn" type="button" :aria-expanded="expanded.has(course.id)"
                      @click="toggleTitle(course.id)">
                {{ expanded.has(course.id) ? '收起' : '查看完整课名' }}
              </button>
            </div>
          </div>
          <p class="hint meta-line">
            <span v-if="createdHere && course.id === createdId" class="created-flag" role="status">新建成功</span>
            <time v-if="courseDate(course.createdAt)" class="tabular" :datetime="course.createdAt">{{ courseDate(course.createdAt) }} 创建</time>
          </p>
          <a v-if="course.role === 'student'" class="card-cta secondary" :href="'?course=' + encodeURIComponent(course.id)"
             :aria-label="'进入课程 ' + course.title">
            <span>进入课程</span>
            <svg class="cta-arrow" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M6 3.5 10.5 8 6 12.5" />
            </svg>
          </a>
          <button v-else class="card-cta secondary" type="button" :aria-label="(course.role === 'teacher' ? '管理课程 ' : '进入校对 ') + course.title"
                  @click="emit('open', course)">
            <span>{{ course.role === 'teacher' ? '管理课程' : '进入校对' }}</span>
            <svg class="cta-arrow" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M6 3.5 10.5 8 6 12.5" />
            </svg>
          </button>
        </div>
      </li>
    </ul>
  </template>

  <dialog ref="dialog" aria-labelledby="create-heading" @cancel="creating && $event.preventDefault()">
    <CourseCover title="" class="dialog-cover" />
    <form :aria-busy="creating" @submit.prevent="!creating && title.trim() && emit('create', title.trim())">
      <div class="dialog-title">
        <h2 id="create-heading">新建课程</h2>
        <p class="hint">仅具备教师建课权限的账号可创建课程；创建后即可上传视频、管理成员并生成字幕与章节。</p>
      </div>
      <div class="field">
        <label for="new-course">课程名称</label>
        <input id="new-course" v-model="title" autofocus required maxlength="200" placeholder="例如：软件工程（2026 春）"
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
.library-head, .retry, .actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--s3);
}
.library-head { margin-bottom: var(--s6); align-items: flex-end; }
.library-heading { display: flex; align-items: baseline; gap: var(--s3); flex-wrap: wrap; }
.library-sub { font-size: var(--text-sm); color: var(--muted); }
.retry { flex-wrap: wrap; }
.retry-banner { margin-bottom: var(--s4); }
.library {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  list-style: none;
  padding: 0;
  gap: var(--s5);
}
.course-card, .skeleton-card, dialog, .blank {
  background: var(--paper);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-card);
}
.course-card {
  position: relative;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  transition: transform var(--dur-base) var(--ease-out), box-shadow var(--dur-base) var(--ease-out);
}
.course-card:hover, .course-card:focus-within {
  box-shadow: var(--shadow-lift);
  transform: translateY(-2px);
}
.course-card:hover :deep(.cover) {
  transform: scale(1.03);
}
.role-float {
  position: absolute;
  top: 12px;
  right: 12px;
  background: rgba(255, 255, 255, 0.92);
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
  box-shadow: 0 2px 8px rgba(17, 24, 39, 0.14);
  border-radius: var(--pill);
  padding: 3px 10px;
}
.details { padding: var(--s5); display: flex; flex-direction: column; flex: 1; }
.name-block { min-width: 0; }
.name h2 { font-size: 1.125rem; line-height: 1.38; color: var(--ink); }
.abbreviated { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.expand-btn { position: relative; z-index: 2; margin-top: 4px; font-size: var(--text-xs); }
.meta-line { margin: var(--s2) 0 var(--s5); display: flex; align-items: center; flex-wrap: wrap; gap: var(--s2); font-size: var(--text-xs); color: var(--subtle); }
.created-flag { color: var(--success); font-weight: 600; }
.card-cta {
  margin-top: auto;
  justify-content: space-between;
  color: var(--ink);
  text-decoration: none;
  background: var(--canvas);
  box-shadow: inset 0 0 0 1px var(--rule);
}
/* 整卡点击热区（菲茨定律），不包裹嵌套交互控件 */
.card-cta::before {
  content: '';
  position: absolute;
  inset: 0;
  z-index: 1;
}
.course-card:hover .card-cta {
  background: var(--accent-soft);
  color: var(--accent);
  box-shadow: inset 0 0 0 1px var(--accent-border);
}
.cta-arrow { transition: transform var(--dur-fast) var(--ease-out); }
.course-card:hover .cta-arrow { transform: translateX(3px); }

/* Skeletons */
.skeleton-card { overflow: hidden; }
.sk-cover { height: 148px; border-radius: 0; }
.sk-body { padding: var(--s5); display: grid; gap: var(--s3); }
.sk-title { height: 22px; width: 72%; }
.sk-meta { height: 14px; width: 42%; margin-bottom: var(--s3); }
.sk-btn { height: 38px; width: 100%; border-radius: var(--radius); }

.blank {
  text-align: center;
  padding: clamp(var(--s10), 10vh, 96px) var(--s6);
  display: grid;
  justify-items: center;
  gap: var(--s2);
}
.blank-icon {
  display: grid;
  place-items: center;
  width: 72px;
  height: 72px;
  border-radius: 18px;
  background: var(--accent-soft);
  color: var(--accent);
  margin-bottom: var(--s2);
}
.blank h2 { margin: 0; }
dialog {
  padding: 0;
  width: min(460px, 92vw);
  color: var(--ink);
  border: none;
  box-shadow: var(--shadow-popover);
  overflow: hidden;
}
dialog::backdrop {
  background: rgba(11, 15, 25, 0.42);
  backdrop-filter: blur(4px);
  -webkit-backdrop-filter: blur(4px);
}
.dialog-cover { height: 78px; }
dialog form { padding: var(--s6); display: grid; gap: var(--s5); }
.dialog-title { display: grid; gap: var(--s1); }
.actions { justify-content: flex-end; }
@media (prefers-reduced-motion: no-preference) {
  dialog[open], .blank { animation: enter .22s var(--ease-out); }
  @keyframes enter { from { opacity: 0; transform: translateY(var(--s2)) scale(.985); } }
}
@media (prefers-reduced-motion: reduce) {
  .course-card, .cta-arrow { transition: none; }
  .course-card:hover { transform: none; }
}
@media (max-width: 960px) { .library { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 640px) {
  .library { grid-template-columns: minmax(0, 1fr); gap: var(--s4); }
  .details { padding: var(--s4); }
  .course-card :deep(.cover-frame) { height: 112px; }
  .library-head h1 { font-size: var(--text-xl); }
}
</style>
