<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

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
  type CourseVideo,
  type UserIdentity,
} from './api'
import AppHeader from './components/AppHeader.vue'
import Brand from './components/Brand.vue'
import LectureSample from './components/LectureSample.vue'
import { type demoAccounts, useLoginFields } from './demoAccounts'
import CourseLibrary from './components/CourseLibrary.vue'
import CourseVideos from './CourseVideos.vue'
import ReviewWorkspace from './components/ReviewWorkspace.vue'
import StudentCourses from './StudentCourses.vue'
import CourseMembersPanel from './components/CourseMembersPanel.vue'
import { recoverCourseAccess, useCourseList, useCourseTitleDraft, useSelectedCourse } from './courseList'
import { resetDefaultCourseMemberPendingStore } from './courseMemberList'
import { publishSessionChange, SESSION_REVISION_KEY, useSessionRecovery } from './sessionRecovery'

const studentCourseId = new URLSearchParams(window.location.search).get('course')

const DemoFill = import.meta.env.DEV
  ? defineAsyncComponent(() => import('./components/DemoFill.vue'))
  : null
const passwordInput = ref<HTMLInputElement | null>(null)

const { username, password, fillDemo, clearPassword, clear } = useLoginFields()
function selectDemo(account: typeof demoAccounts[number], localPassword: string): void {
  fillDemo(account, localPassword)
  passwordInput.value?.focus()
}

const usernameInput = ref<HTMLInputElement | null>(null)
const loggingIn = ref(false)
const loggingOut = ref(false)

const {
  user, error, sessionLoading, recovering, health, backendUnavailable, loginBlocked,
  restoreSession, refreshHealth, retryBackend, signIn, signOut, sessionVersion, isCurrentSession,
} = useSessionRecovery({
  currentUser,
  checkHealth,
  onAuthenticated: handleRestoredSession,
  isLoginPending: () => loggingIn.value,
})
const {
  courses,
  hasLoaded: coursesLoaded,
  coursesLoading,
  coursesRefreshing,
  coursesError,
  coursesRefreshError,
  refreshErrorForCourse,
  loadCourses,
  refreshCourses,
  upsertCreatedCourse,
  applyRenamedCourse,
  resetCourses,
} = useCourseList(
  listCourses, isCurrentSession, handleCourseSessionError,
)
let courseSessionId = 0
const createError = ref('')
const createdId = ref<string | null>(null)
const creating = ref(false)
const renameError = ref('')
const savingId = ref<string | null>(null)
const {
  selectedCourseId, selectedCourse, openCourse: selectCourse,
  closeCourse: closeSelectedCourse, refreshAfterAccessDenied,
} = useSelectedCourse(courses, loadCourses, () => {
  renameError.value = ''
})
const {
  editingTitle,
  titleChangedNotice,
  openDraft: openTitleDraft,
  resetDraft: resetTitleDraft,
  applySavedTitle,
  adoptLatestTitle,
} = useCourseTitleDraft(selectedCourse)
const courseListError = computed(() => refreshErrorForCourse(selectedCourseId.value) || coursesError.value)

const reviewVideo = ref<CourseVideo>()
const reviewNotice = ref<'' | 'missing' | 'denied'>('')
const checkingAccess = ref(false)
let recoveryId = 0

function openReview(video: CourseVideo) {
  reviewNotice.value = ''
  reviewVideo.value = video
}

const reviewPanel = ref<InstanceType<typeof ReviewWorkspace>>()
function returnToCourses() {
  if (!reviewPanel.value || reviewPanel.value.canLeave()) closeCourse()
}
function closeReview(missing = false) {
  reviewVideo.value = undefined
  reviewNotice.value = missing ? 'missing' : ''
}
const studentVerified = ref(false)
const currentRole = computed(() => studentVerified.value ? 'student' : selectedCourse.value?.role)

watch(selectedCourse, (course) => {
  if (!course && selectedCourseId.value !== null) closeCourse()
})

function resetCourseSession(): void {
  studentVerified.value = false
  courseSessionId++
  resetDefaultCourseMemberPendingStore()
  resetCourses()
  createError.value = ''
  createdId.value = null
  creating.value = false
  savingId.value = null
  closeCourse()
}

function handleRestoredSession(): void {
  resetCourseSession()
  clear()
  if (studentCourseId === null) void loadCourses()
}

function applyIdentity(identity: UserIdentity, revision?: string | null): void {
  resetCourseSession()
  clear()
  signIn(identity, revision)
  if (studentCourseId === null) void loadCourses()
}

function restoreSharedSession(): void {
  resetCourseSession()
  clearPassword()
  void restoreSession()
}

function syncSharedSession(): void {
  if (!loggingIn.value && !loggingOut.value && !isCurrentSession()) restoreSharedSession()
}

function onSharedSessionChange(event: StorageEvent): void {
  if (event.key === SESSION_REVISION_KEY || event.key === null) syncSharedSession()
}

function refreshRestoredPage(event: PageTransitionEvent): void {
  if (event.persisted && !loggingIn.value && !loggingOut.value) restoreSharedSession()
}

async function submitLogin(): Promise<void> {
  if (loggingIn.value || loginBlocked.value || !username.value.trim() || !password.value) return
  loggingIn.value = true
  error.value = ''
  try {
    const identity = await login(username.value.trim(), password.value)
    const changedInAnotherTab = !isCurrentSession()
    const revision = publishSessionChange()
    if (changedInAnotherTab) restoreSharedSession()
    else applyIdentity(identity, revision)
  } catch (failure) {
    error.value = failure instanceof ApiError && failure.status === 401
      ? '账号或密码有误，或账号当前不可用。'
      : '暂时无法登录，请稍后重试。'
  } finally {
    clearPassword()
    loggingIn.value = false
    syncSharedSession()
    if (error.value) {
      await nextTick()
      passwordInput.value?.focus()
    }
  }
}

async function returnToLogin(message = '', revision?: string | null): Promise<void> {
  clearPassword()
  signOut(message, revision)
  resetCourseSession()
  await nextTick()
  usernameInput.value?.focus()
}

async function submitLogout(): Promise<void> {
  if (loggingOut.value || (reviewPanel.value && !reviewPanel.value.canLeave())) return
  loggingOut.value = true
  error.value = ''
  try {
    await logout()
    const changedInAnotherTab = !isCurrentSession()
    const revision = publishSessionChange()
    if (changedInAnotherTab) restoreSharedSession()
    else await returnToLogin('', revision)
  } catch {
    error.value = '退出失败，请重试。'
  } finally {
    loggingOut.value = false
    syncSharedSession()
  }
}

function handleSessionExpired(): void {
  if (loggingOut.value) return
  if (!isCurrentSession()) syncSharedSession()
  else void returnToLogin('登录会话已失效，请重新登录。')
}

function handleCourseSessionError(failure: unknown): boolean {
  if (!(failure instanceof ApiError) || failure.status !== 401) return false
  handleSessionExpired()
  return true
}

async function submitCreate(title: string): Promise<void> {
  title = title.trim()
  if (!user.value || creating.value || !title) return
  const session = courseSessionId
  creating.value = true
  createError.value = ''
  try {
    const created = await createCourse(title)
    if (session !== courseSessionId || !isCurrentSession()) return
    upsertCreatedCourse(created)
    createdId.value = created.id
    await refreshCourses({ reason: 'create', courseId: created.id })
  } catch (failure) {
    if (session !== courseSessionId || !isCurrentSession()) return
    if (handleCourseSessionError(failure)) return
    createError.value = failure instanceof ApiError && failure.status === 403
      ? '当前账号没有创建课程的权限。'
      : failure instanceof ApiError && failure.status === 422
        ? '课程名称不能为空，且不超过 200 个字符。'
        : '创建课程失败，请稍后重试。'
  } finally {
    if (session === courseSessionId) creating.value = false
  }
}

function openCourse(course: CourseListItem): void {
  reviewNotice.value = ''
  selectCourse(course)
  openTitleDraft(course)
}

function closeCourse(): void {
  recoveryId++
  checkingAccess.value = false
  closeReview()
  closeSelectedCourse()
  renameError.value = ''
  resetTitleDraft()
}

async function handleCourseAccessDenied(): Promise<void> {
  const courseId = selectedCourseId.value
  if (!courseId || checkingAccess.value) return
  const ticket = ++recoveryId
  checkingAccess.value = true
  const fromReview = !!reviewVideo.value
  const sessionId = sessionVersion()
  const isCurrent = () => ticket === recoveryId && selectedCourseId.value === courseId &&
    !loggingOut.value && isCurrentSession(sessionId)
  try {
    // 审核稿已清空。等角色复核完毕再挂载列表，避免同时触发第二次 403。
    const result = await recoverCourseAccess({
      courseId,
      currentUserId: user.value?.id ?? null,
      isCurrentSession: isCurrent,
      readCurrentUser: currentUser,
      refreshRole: refreshAfterAccessDenied,
      switchIdentity: applyIdentity,
      sessionExpired: handleSessionExpired,
    })
    if (result === 'unavailable' && isCurrent()) coursesError.value = '暂时无法确认当前账号，请稍后重试。'
  } finally {
    if (ticket === recoveryId) {
      checkingAccess.value = false
      if (fromReview) {
        reviewVideo.value = undefined
        if (selectedCourseId.value === courseId) reviewNotice.value = 'denied'
      }
    }
  }
}

async function submitRename(course: CourseListItem): Promise<void> {
  const title = editingTitle.value.trim()
  if (!user.value || !title || savingId.value) return
  const session = courseSessionId
  savingId.value = course.id
  renameError.value = ''
  try {
    const updated = await renameCourse(course.id, title)
    if (session !== courseSessionId || !isCurrentSession()) return
    applySavedTitle(course.id, updated.title)
    applyRenamedCourse(updated)
    await refreshCourses({ reason: 'rename', courseId: course.id })
  } catch (failure) {
    if (session !== courseSessionId || !isCurrentSession()) return
    if (handleCourseSessionError(failure)) return
    if (selectedCourseId.value !== course.id) return
    renameError.value = failure instanceof ApiError && failure.status === 403
      ? '没有修改该课程的权限。'
      : failure instanceof ApiError && failure.status === 422
        ? '课程名称不能为空，且不超过 200 个字符。'
        : '修改课程失败，请稍后重试。'
  } finally {
    if (session === courseSessionId) savingId.value = null
  }
}

async function retryCoursesRefresh(): Promise<void> {
  if (coursesRefreshing.value || coursesLoading.value || savingId.value) return
  await refreshCourses()
}

onMounted(() => {
  void restoreSession()
  void refreshHealth()
  window.addEventListener('pageshow', refreshRestoredPage)
  window.addEventListener('storage', onSharedSessionChange)
})

onBeforeUnmount(() => {
  window.removeEventListener('pageshow', refreshRestoredPage)
  window.removeEventListener('storage', onSharedSessionChange)
})
</script>

<template>
  <AppHeader v-if="user" :username="user.username" :role="currentRole"
             :student-page="studentCourseId !== null"
             :review-page="!!reviewVideo" :saving="!!savingId || !!reviewPanel?.saving || checkingAccess"
             :logging-out="loggingOut" @back="returnToCourses" @logout="submitLogout" />

  <main v-if="!user && sessionLoading" class="session-check" aria-busy="true">
    <p role="status" class="state">正在检查登录状态…</p>
  </main>

  <main v-else-if="!user" class="login">
    <div class="showcase">
      <Brand />
      <div class="sample">
        <h2>课程视频智能平台</h2>
        <LectureSample />
      </div>
    </div>
    <div class="login-body">
      <section class="panel" :aria-busy="loggingIn || recovering">
        <h1>登录</h1>
        <form class="form" @submit.prevent="submitLogin">
          <div class="field">
            <label for="username">账号</label>
            <input id="username" ref="usernameInput" v-model="username" name="username" placeholder="请输入账号"
                   autocomplete="username" required maxlength="128" :disabled="loggingIn || recovering">
          </div>
          <div class="field">
            <label for="password">密码</label>
            <input id="password" ref="passwordInput" v-model="password" name="password" type="password" placeholder="请输入密码"
                   autocomplete="current-password" required maxlength="1024" :disabled="loggingIn || recovering">
          </div>
          <p v-if="error" class="error" role="alert">{{ error }}</p>
          <button class="primary" type="submit" :disabled="loggingIn || recovering || !username.trim() || !password">
            {{ loggingIn ? '正在登录…' : '登录' }}
            <svg v-if="!loggingIn" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
              <path d="M3 12h17m-7-7 7 7-7 7"/>
            </svg>
          </button>
        </form>
        <DemoFill v-if="DemoFill && !loggingIn && !recovering" @select="selectDemo" />
      </section>
    </div>
  </main>

  <main v-else class="workspace" :class="{ 'student-workspace': studentCourseId !== null, 'review-workspace': !!reviewVideo }">
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <StudentCourses v-if="studentCourseId !== null"
                    :key="user.id" :course-id="studentCourseId" @verified="studentVerified = $event"
                    @session-expired="handleSessionExpired" />
    <p v-else-if="checkingAccess && reviewVideo" role="status" class="state">正在核对课程权限…</p>
    <ReviewWorkspace v-else-if="reviewVideo && selectedCourse && (currentRole === 'teacher' || currentRole === 'ta')"
      ref="reviewPanel" :key="reviewVideo.id" :video="reviewVideo" :teacher="currentRole === 'teacher'"
      @close="closeReview()" @missing="closeReview(true)" @access-denied="handleCourseAccessDenied"
      @session-expired="handleSessionExpired" />
    <section v-else class="courses" aria-labelledby="courses-title" :aria-busy="coursesLoading || coursesRefreshing">
      <header v-if="selectedCourse" class="courses-head">
        <h1 id="courses-title">{{ selectedCourse.title }}</h1>
      </header>

      <section v-if="selectedCourse" class="course-settings" aria-labelledby="course-settings-title">
        <header class="course-settings-head">
          <h3 id="course-settings-title">
            {{ selectedCourse.role === 'teacher' ? '管理课程' : '查看视频' }}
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
        <div v-if="renameError || courseListError || (selectedCourse.role === 'teacher' && titleChangedNotice)" class="course-feedback">
          <div v-if="selectedCourse.role === 'teacher' && titleChangedNotice" class="course-notice" role="status">
            <span>{{ titleChangedNotice }}</span>
            <button class="link" type="button" :disabled="!!savingId" @click="adoptLatestTitle">
              采用最新名称
            </button>
          </div>
          <p v-if="renameError" class="error" role="alert">{{ renameError }}</p>
          <div v-if="courseListError" class="error course-retry" role="alert">
            <span>{{ courseListError }}</span>
            <button
              class="link"
              type="button"
              :disabled="coursesRefreshing || coursesLoading || !!savingId"
              @click="retryCoursesRefresh"
            >
              {{ coursesRefreshing ? '正在刷新…' : '重试' }}
            </button>
          </div>
        </div>
        <p v-if="reviewNotice" role="alert" class="error">
          {{ reviewNotice === 'denied' ? '当前账号已无权审核该视频。' : '视频已不可用，已重新读取视频列表。' }}
        </p>
        <CourseVideos
          :key="`videos-${selectedCourse.id}`"
          :user-id="user.id"
          :course-id="selectedCourse.id"
          :can-upload="selectedCourse.role === 'teacher'"
          :role-just-checked="reviewNotice === 'denied'"
          @review="openReview"
          @session-expired="handleSessionExpired"
          @access-denied="handleCourseAccessDenied"
        />
        <CourseMembersPanel v-if="selectedCourse.role === 'teacher'"
                            :key="`members-${selectedCourse.id}`" :course-id="selectedCourse.id" />
      </section>
      <CourseLibrary v-else :key="courseSessionId" :courses="courses" :has-loaded="coursesLoaded"
                     :loading="coursesLoading" :refreshing="coursesRefreshing" :error="coursesError"
                     :refresh-error="coursesRefreshError" :creating="creating" :create-error="createError"
                     :created-id="createdId" @open="openCourse" @retry="loadCourses"
                     @retry-refresh="retryCoursesRefresh" @create="submitCreate" @clear-error="createError = ''" />
    </section>

  </main>
  <aside v-if="backendUnavailable && health !== 'checking'" class="outage error" role="alert">
    {{ health === 'error' ? '暂时无法连接后端服务' : '暂时无法检查登录状态' }}
    <button class="link" :disabled="sessionLoading || loggingIn || loggingOut || recovering" @click="retryBackend">重新检查</button>
  </aside>
</template>

<style>
.login {
  display: grid;
  grid-template-columns: 52% 1fr;
  min-height: 100svh;
  background: var(--paper);
}
.showcase {
  position: relative;
  min-height: 690px;
  background: linear-gradient(155deg, var(--canvas), var(--accent-soft));
  border-right: var(--border);
  padding: var(--s12) 4vw var(--s12) 7vw;
}
.sample { margin-top: max(65px, calc(50svh - 293px)); }
.sample h2 { font-size: var(--text-display); letter-spacing: -.04em; }
.login-body { display: grid; place-items: center; padding: var(--s10); }
.panel { width: min(100%, 364px); min-height: 390px; }
.panel h1 { margin-bottom: var(--s8); }
.form { display: grid; gap: var(--s5); --control-height: 48px; }
.form .primary { margin-top: var(--s1); font-size: var(--text-base); }
.form input { padding-inline: var(--s4); }
.outage {
  position: sticky;
  bottom: var(--s4);
  margin: 0 auto;
  width: max-content;
  max-width: 95%;
  box-shadow: var(--shadow);
}
.outage .link { margin-left: var(--s3); }
.session-check { min-height: 100svh; display: grid; place-items: center; padding: var(--s6); }
.workspace { width: var(--content-width); margin: auto; padding-block: var(--s12); }
.workspace.review-workspace { width: min(1560px, 96%); padding-block: var(--s4); }
.workspace.student-workspace {
  width: 100%;
  padding: var(--s4) clamp(var(--s4), 2vw, var(--s6)) var(--s5);
}
@media (min-width: 961px) {
  .workspace.student-workspace {
    min-height: calc(100svh - var(--nav-height));
    display: flex;
    flex-direction: column;
  }
}
.courses-head, .course-settings-head { margin-bottom: var(--s6); }
.course-list {
  background: var(--paper);
  list-style: none;
  border: var(--border);
  border-radius: var(--radius-lg);
  padding: 0;
  box-shadow: var(--shadow);
}
.course-item, .course-settings-head, .inline-form {
  display: flex;
  align-items: center;
  gap: var(--s4);
}
.course-item { padding: var(--s5) var(--s6); }
.course-item + .course-item { border-top: var(--border); }
.course-item:hover { background: var(--canvas); }
.course-item .link { margin-left: auto; flex: none; }
.course-item .link::after { content: ''; display: inline-block; width: 6px; height: 6px; border: solid currentColor; border-width: 1.5px 1.5px 0 0; transform: rotate(45deg); margin: 0 var(--s1) 2px var(--s2); }
.course-title { overflow-wrap: anywhere; font-weight: 600; }
.course-settings-head { justify-content: space-between; }
.inline-form label { flex: none; }
.inline-form input { max-width: 360px; }
.workspace .error { margin-block: var(--s4); }
.course-feedback { display: grid; gap: var(--s3); margin-block: var(--s4); }
.course-feedback .error { margin-block: 0; }
.course-retry, .course-notice {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--s3);
}
.course-notice {
  background: var(--warning-soft);
  color: var(--warning);
  border-radius: var(--radius);
  padding: var(--s3);
  font-size: var(--text-sm);
}
.course-notice span {
  min-width: 0;
  overflow-wrap: anywhere;
}
@media (max-width: 900px) {
  .login { grid-template-columns: 1fr; grid-template-rows: auto 1fr; }
  .showcase { min-height: auto; border: none; padding: var(--s6) 7vw; }
  .sample { margin: 0; }
  .sample h2 { font-size: var(--text-base); letter-spacing: normal; margin-top: var(--s2); }
  .sample figure { display: none; }
  .sample .waves { width: 40%; height: 100%; left: auto; right: 0; }
  .login-body { padding: var(--s8) 7vw; }
}
@media (max-width: 700px) {
  .workspace { padding-block: var(--s6); }
  .workspace.student-workspace { width: 100%; padding: 0 0 var(--s6); }
  .workspace.student-workspace > .error { margin: var(--s3); }
  .course-item, .inline-form { flex-wrap: wrap; gap: var(--s2); }
  .course-item { padding: var(--s4); }
  .course-title { flex: 1 0 100%; }
  .inline-form label { width: 100%; }
  .inline-form input { flex: 1; }
}
@media (max-width: 700px) {
  .workspace.review-workspace { width: 100%; padding: 0 0 var(--s4); }
}
@media (min-width: 961px) and (max-height: 650px) {
  .workspace.review-workspace { padding-block: var(--s2); }
}
</style>
