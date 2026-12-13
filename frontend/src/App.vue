<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'

import {
  ApiError,
  checkHealth,
  createCourse,
  currentUser,
  listCourses,
  login,
  logout,
  renameCourse,
  type CourseListItem,
  type CourseRole,
  type UserIdentity,
} from './api'
import CourseVideos from './CourseVideos.vue'
import StudentCourses from './StudentCourses.vue'
import CourseMembersPanel from './components/CourseMembersPanel.vue'
import { useCourseList } from './courseList'
import { resetDefaultCourseMemberPendingStore } from './courseMemberList'

const ROLE_LABELS: Record<CourseRole, string> = { teacher: '教师', ta: '助教', student: '学生' }
const studentCourseId = new URLSearchParams(window.location.search).get('course')

const user = ref<UserIdentity | null>(null)
const username = ref('')
const password = ref('')
const usernameInput = ref<HTMLInputElement | null>(null)
const sessionLoading = ref(true)
const submitting = ref(false)
const error = ref('')
const health = ref<'checking' | 'ok' | 'error'>('checking')

const { courses, coursesLoading, coursesError, loadCourses, resetCourses } = useCourseList(listCourses)
let courseSessionId = 0
const newTitle = ref('')
const creating = ref(false)
const selectedCourseId = ref<string | null>(null)
const editingTitle = ref('')
const savingId = ref<string | null>(null)
const selectedCourse = computed(() => courses.value.find(
  course => course.id === selectedCourseId.value && (course.role === 'teacher' || course.role === 'ta'),
))

function roleLabel(role: CourseRole): string {
  return ROLE_LABELS[role]
}

function studentCourseLink(courseId: string): string {
  return `?${new URLSearchParams({ course: courseId })}`
}

function resetCourseSession(): void {
  courseSessionId++
  resetDefaultCourseMemberPendingStore()
  resetCourses()
  newTitle.value = ''
  creating.value = false
  savingId.value = null
  closeCourse()
}

async function restoreSession(): Promise<void> {
  try {
    user.value = await currentUser()
  } catch {
    error.value = '暂时无法检查登录状态，请稍后重试。'
  } finally {
    sessionLoading.value = false
  }
  if (user.value && studentCourseId === null) await loadCourses()
}

function refreshRestoredStudentPage(event: PageTransitionEvent): void {
  if (!event.persisted || studentCourseId === null) return
  sessionLoading.value = true
  user.value = null
  error.value = ''
  resetCourseSession()
  void restoreSession()
}

async function refreshHealth(): Promise<void> {
  health.value = 'checking'
  try {
    await checkHealth()
    health.value = 'ok'
  } catch {
    health.value = 'error'
  }
}

async function submitLogin(): Promise<void> {
  if (submitting.value || !username.value.trim() || !password.value) return
  submitting.value = true
  error.value = ''
  try {
    user.value = await login(username.value.trim(), password.value)
    if (studentCourseId === null) void loadCourses()
  } catch (failure) {
    error.value = failure instanceof ApiError && failure.status === 401
      ? '账号或密码有误，或账号当前不可用。'
      : '暂时无法登录，请稍后重试。'
  } finally {
    password.value = ''
    submitting.value = false
  }
}

async function returnToLogin(message = ''): Promise<void> {
  user.value = null
  resetCourseSession()
  error.value = message
  await nextTick()
  usernameInput.value?.focus()
}

async function submitLogout(): Promise<void> {
  if (submitting.value) return
  submitting.value = true
  error.value = ''
  try {
    await logout()
    await returnToLogin()
  } catch {
    error.value = '退出失败，请重试。'
  } finally {
    submitting.value = false
  }
}

async function submitCreate(): Promise<void> {
  const title = newTitle.value.trim()
  if (!user.value || creating.value || !title) return
  const session = courseSessionId
  creating.value = true
  coursesError.value = ''
  try {
    await createCourse(title)
    if (session !== courseSessionId) return
    newTitle.value = ''
    await loadCourses()
  } catch (failure) {
    if (session !== courseSessionId) return
    coursesError.value = failure instanceof ApiError && failure.status === 403
      ? '当前账号没有创建课程的权限。'
      : failure instanceof ApiError && failure.status === 422
        ? '课程名称不能为空，且不超过 200 个字符。'
        : '创建课程失败，请稍后重试。'
  } finally {
    if (session === courseSessionId) creating.value = false
  }
}

function openCourse(course: CourseListItem): void {
  selectedCourseId.value = course.id
  editingTitle.value = course.title
}

function closeCourse(): void {
  selectedCourseId.value = null
  editingTitle.value = ''
}

async function submitRename(course: CourseListItem): Promise<void> {
  const title = editingTitle.value.trim()
  if (!user.value || !title || savingId.value) return
  const session = courseSessionId
  savingId.value = course.id
  coursesError.value = ''
  try {
    const updated = await renameCourse(course.id, title)
    if (session !== courseSessionId) return
    editingTitle.value = updated.title
    await loadCourses()
  } catch (failure) {
    if (session !== courseSessionId) return
    coursesError.value = failure instanceof ApiError && failure.status === 403
      ? '没有修改该课程的权限。'
      : failure instanceof ApiError && failure.status === 422
        ? '课程名称不能为空，且不超过 200 个字符。'
        : '修改课程失败，请稍后重试。'
  } finally {
    if (session === courseSessionId) savingId.value = null
  }
}

onMounted(() => {
  void restoreSession()
  void refreshHealth()
  window.addEventListener('pageshow', refreshRestoredStudentPage)
})

onBeforeUnmount(() => window.removeEventListener('pageshow', refreshRestoredStudentPage))
</script>

<template>
  <div class="shell">
    <header class="masthead">
      <p>课程视频智能平台</p>
    </header>

    <main class="layout" :class="{ 'student-detail': user && studentCourseId !== null }">
      <section class="intro" aria-labelledby="page-title">
        <h1 id="page-title">{{ user ? (studentCourseId === null ? '课程' : '课程视频') : '登录' }}</h1>
        <p v-if="!user">使用你的项目账号访问课程平台。</p>
        <p v-else-if="studentCourseId === null">管理你负责的课程，或查看已加入的课程。</p>
      </section>

      <section class="panel" :aria-busy="sessionLoading || submitting">
        <p v-if="sessionLoading" role="status">正在检查登录状态…</p>

        <template v-else-if="user">
          <p class="account-label">当前账号</p>
          <p class="account-name">{{ user.username }}</p>
          <p v-if="error" class="error" role="alert">{{ error }}</p>
          <button class="secondary" type="button" :disabled="submitting" @click="submitLogout">
            {{ submitting ? '正在退出…' : '退出登录' }}
          </button>
        </template>

        <form v-else class="form" @submit.prevent="submitLogin">
          <div class="field">
            <label for="username">账号</label>
            <input id="username" ref="usernameInput" v-model="username" name="username"
                   autocomplete="username" required maxlength="128" :disabled="submitting">
          </div>
          <div class="field">
            <label for="password">密码</label>
            <input id="password" v-model="password" name="password" type="password"
                   autocomplete="current-password" required maxlength="1024" :disabled="submitting">
          </div>
          <p v-if="error" class="error" role="alert">{{ error }}</p>
          <button class="primary" type="submit" :disabled="submitting || !username.trim() || !password">
            {{ submitting ? '正在登录…' : '登录' }}
          </button>
        </form>
      </section>
    </main>

    <StudentCourses v-if="user && studentCourseId !== null"
                    :key="user.id" :course-id="studentCourseId"
                    @session-expired="returnToLogin('登录会话已失效，请重新登录。')" />
    <section v-else-if="user" class="courses" aria-labelledby="courses-title" :aria-busy="coursesLoading">
      <header class="courses-head">
        <h2 id="courses-title">我的课程</h2>
        <p class="hint">教师可以创建课程，并修改自己管理的课程名称。</p>
      </header>

      <section v-if="selectedCourse" class="course-settings" aria-labelledby="course-settings-title">
        <header class="course-settings-head">
          <h3 id="course-settings-title">
            {{ selectedCourse.role === 'teacher' ? '管理课程' : '查看视频' }} · {{ selectedCourse.title }}
          </h3>
          <button class="link" type="button" :disabled="!!savingId" @click="closeCourse">返回课程列表</button>
        </header>
        <form v-if="selectedCourse.role === 'teacher'" class="inline-form" @submit.prevent="submitRename(selectedCourse)">
          <label for="course-name">课程名称</label>
          <input id="course-name" v-model="editingTitle" maxlength="200" required :disabled="!!savingId">
          <button class="primary compact" type="submit" :disabled="!!savingId || !editingTitle.trim()">
            {{ savingId ? '保存中…' : '保存' }}
          </button>
        </form>
        <CourseVideos
          :key="`videos-${selectedCourse.id}`"
          :course-id="selectedCourse.id"
          :can-upload="selectedCourse.role === 'teacher'"
          @session-expired="returnToLogin('登录会话已失效，请重新登录。')"
        />
        <CourseMembersPanel v-if="selectedCourse.role === 'teacher'"
                            :key="`members-${selectedCourse.id}`" :course-id="selectedCourse.id" />
      </section>
      <template v-else>
        <p v-if="coursesLoading" role="status">正在加载课程…</p>
        <p v-else-if="courses.length === 0 && !coursesError" class="empty">还没有课程。</p>
        <ul v-else-if="courses.length" class="course-list">
          <li v-for="course in courses" :key="course.id" class="course-item">
            <span class="course-title">{{ course.title }}</span>
            <span class="role" :data-role="course.role">{{ roleLabel(course.role) }}</span>
            <button v-if="course.role === 'teacher'" class="link" type="button"
                    :aria-label="`管理课程 ${course.title}`" @click="openCourse(course)">
              管理课程
            </button>
            <button v-else-if="course.role === 'ta'" class="link" type="button"
                    :aria-label="`查看视频 ${course.title}`" @click="openCourse(course)">
              查看视频
            </button>
            <a v-else class="link" :href="studentCourseLink(course.id)" :aria-label="`进入课程 ${course.title}`">
              进入课程
            </a>
          </li>
        </ul>

        <form class="create-form" @submit.prevent="submitCreate">
          <label for="new-course">新建课程</label>
          <input id="new-course" v-model="newTitle" maxlength="200" placeholder="课程名称"
                 :disabled="creating">
          <button class="primary compact" type="submit" :disabled="creating || !newTitle.trim()">
            {{ creating ? '创建中…' : '创建课程' }}
          </button>
        </form>
      </template>

      <p v-if="coursesError" class="error" role="alert">{{ coursesError }}</p>
    </section>

    <footer class="footer" :data-status="health">
      <span role="status">
        <template v-if="health === 'checking'">正在检查服务状态…</template>
        <template v-else-if="health === 'ok'">服务运行正常</template>
        <template v-else>暂时无法连接后端服务</template>
      </span>
      <button v-if="health === 'error'" class="link" type="button" @click="refreshHealth">重新检查</button>
    </footer>
  </div>
</template>

<style>
:root {
  font-family: 'Helvetica Neue', 'PingFang SC', 'Microsoft YaHei', sans-serif;
  color: #191b22;
  background: #fff;
  font-synthesis: none;
  --accent: #002fa7;
  --muted: #535861;
  --rule: #d5d7de;
  --surface: #f7f7f8;
}

* { box-sizing: border-box; }
body { margin: 0; }
button, input { font: inherit; }
button { cursor: pointer; }
button:disabled { cursor: not-allowed; }

.shell {
  width: min(70rem, calc(100% - clamp(2rem, 10vw, 8rem)));
  min-height: 100vh;
  margin-inline: auto;
  display: flex;
  flex-direction: column;
}

.masthead {
  border-block-end: 1px solid var(--rule);
  padding-block: 1.4rem;
  font-size: .95rem;
  font-weight: 700;
}
.masthead p { margin: 0; }

.layout {
  display: grid;
  grid-template-columns: minmax(12rem, 1fr) minmax(18rem, 28rem);
  gap: clamp(2rem, 7vw, 7rem);
  align-items: start;
  padding-block: clamp(3rem, 12vh, 9rem);
}

.intro h1 {
  margin: 0;
  font-size: clamp(3rem, 9vw, 6.25rem);
  line-height: 1.05;
  letter-spacing: -.04em;
}
.intro p { margin: 1rem 0 0; color: var(--muted); line-height: 1.65; }

.layout.student-detail { align-items: center; padding-block: 1.5rem; }
.student-detail .intro h1 { font-size: clamp(2rem, 6vw, 3.5rem); }
.student-detail .panel { padding: 1.25rem; }

.panel {
  border-block-start: 4px solid var(--accent);
  border-inline: 1px solid var(--rule);
  border-block-end: 1px solid var(--rule);
  padding: clamp(1.35rem, 4vw, 2.5rem);
  background: var(--surface);
}
.panel p:first-child { margin-top: 0; }
.form, .field { display: grid; }
.form { gap: 1.25rem; }
.field { gap: .5rem; }
label, .account-label { font-size: .9rem; font-weight: 700; }
input {
  width: 100%;
  min-height: 2.875rem;
  border: 1px solid #848995;
  border-radius: 0;
  background: #fff;
  color: inherit;
  padding: .65rem .75rem;
}

.primary, .secondary {
  min-height: 2.875rem;
  border: 1px solid var(--accent);
  border-radius: 0;
  padding: .65rem 1.15rem;
  font-weight: 700;
}
.primary { background: var(--accent); color: #fff; }
.secondary { background: transparent; color: var(--accent); }
.primary:disabled { opacity: .55; }
.compact { min-height: 2.5rem; padding: .45rem .9rem; }

:focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; }
.account-name { margin: 0 0 1.5rem; font-size: 1.5rem; overflow-wrap: anywhere; }
.error { margin: 0 0 .25rem; color: #191b22; font-size: .9rem; line-height: 1.5; }

.courses {
  border-block-start: 1px solid var(--rule);
  padding-block: clamp(2rem, 6vw, 3.5rem) clamp(2.5rem, 8vw, 4rem);
}
.courses-head { display: flex; flex-wrap: wrap; align-items: baseline; gap: .5rem 1.5rem; }
.courses-head h2 { margin: 0; font-size: 1.35rem; letter-spacing: -.01em; }
.hint, .empty { margin: 0; color: var(--muted); font-size: .9rem; }

.course-list { list-style: none; margin: 1.75rem 0 0; padding: 0; display: grid; gap: .5rem; }
.course-item {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: .75rem 1rem;
  border: 1px solid var(--rule);
  padding: .85rem 1rem;
}
.course-title { font-weight: 700; overflow-wrap: anywhere; }
.role {
  border: 1px solid var(--rule);
  padding: .15rem .5rem;
  font-size: .8rem;
  color: var(--muted);
}
.role[data-role='teacher'] { border-color: var(--accent); color: var(--accent); }

.course-settings { margin-top: 1.75rem; padding: 1rem; border: 1px solid var(--rule); }
.course-settings-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline; gap: .5rem 1rem; margin-bottom: 1rem; }
.course-settings h3 { margin: 0; overflow-wrap: anywhere; }
.inline-form { display: flex; flex-wrap: wrap; align-items: center; gap: .5rem; width: 100%; }
.inline-form input { flex: 1 1 12rem; min-height: 2.5rem; }

.create-form {
  display: flex;
  flex-wrap: wrap;
  align-items: end;
  gap: .75rem 1rem;
  margin-top: 1.75rem;
  padding-top: 1.75rem;
  border-block-start: 1px solid var(--rule);
}
.create-form label { flex-basis: 100%; }
.create-form input { flex: 1 1 16rem; }

.footer {
  display: flex;
  align-items: center;
  gap: 1rem;
  border-block-start: 1px solid var(--rule);
  padding-block: 1.15rem;
  margin-top: auto;
  color: var(--muted);
  font-size: .85rem;
}
.link { background: none; border: none; padding: 0; color: var(--accent); text-decoration: underline; }

@media (max-width: 42rem) {
  .layout { grid-template-columns: 1fr; padding-block: 3rem; }
}
</style>
