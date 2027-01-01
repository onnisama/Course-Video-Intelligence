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
  type FeedbackTargetType,
  type UserIdentity,
} from './api'
import AppHeader from './components/AppHeader.vue'
import Brand from './components/Brand.vue'
import LectureSample from './components/LectureSample.vue'
import { type demoAccounts, useLoginFields } from './demoAccounts'
import CourseLibrary from './components/CourseLibrary.vue'
import CourseWorkspace from './components/CourseWorkspace.vue'
import ReviewWorkspace from './components/ReviewWorkspace.vue'
import StudentCourses from './StudentCourses.vue'
import { recoverCourseAccess, useCourseList, useCourseTitleDraft, useSelectedCourse } from './courseList'
import { resetDefaultFeedbackPendingStore } from './courseFeedback'
import { resetDefaultCourseMemberPendingStore } from './courseMemberList'
import { parseAppLocation } from './learningHelpers'
import { publishSessionChange, SESSION_REVISION_KEY, useSessionRecovery } from './sessionRecovery'

const initialLocation = parseAppLocation(window.location.search)
const studentCourseId = ref<string | null>(initialLocation.studentCourseId)
const pendingManageCourseId = ref<string | null>(initialLocation.manageCourseId)
const pendingReviewVideoId = ref<string | null>(initialLocation.reviewVideoId)
let syncingHistory = false

function buildUrl(search: string): string {
  return search ? `${window.location.pathname}?${search}` : window.location.pathname
}

function updateUrl(search: string, mode: 'push' | 'replace' = 'push'): void {
  try {
    const nextUrl = buildUrl(search)
    const currentUrl = `${window.location.pathname}${window.location.search}`
    if (nextUrl === currentUrl) return
    if (mode === 'replace') window.history.replaceState(null, '', nextUrl)
    else window.history.pushState(null, '', nextUrl)
  } catch {
    // 忽略异常 history 环境
  }
}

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
const reviewTarget = ref<{ targetType: FeedbackTargetType; targetId: string } | null>(null)
const reviewNotice = ref<'' | 'missing' | 'denied'>('')
const checkingAccess = ref(false)
let recoveryId = 0

function openReview(video: CourseVideo, target?: { targetType: FeedbackTargetType; targetId: string }) {
  reviewNotice.value = ''
  reviewTarget.value = target ?? null
  reviewVideo.value = video
  if (!syncingHistory && studentCourseId.value === null) {
    updateUrl(`manage=${encodeURIComponent(video.courseId)}&review=${encodeURIComponent(video.id)}`, 'push')
  }
}

const courseWorkspace = ref<InstanceType<typeof CourseWorkspace>>()
const reviewPanel = ref<InstanceType<typeof ReviewWorkspace>>()
function canLeaveReview() {
  return reviewPanel.value?.canLeave() ?? true
}
function canLeaveCourse() {
  return canLeaveReview() && (courseWorkspace.value?.canLeave() ?? true)
}
function returnToCourses() {
  if (canLeaveCourse()) closeCourse()
}
function returnToCourseFromReview() {
  if (canLeaveReview()) closeReview()
}
function closeReview(missing = false) {
  const courseId = selectedCourseId.value
  reviewVideo.value = undefined
  reviewTarget.value = null
  reviewNotice.value = missing ? 'missing' : ''
  if (!syncingHistory && studentCourseId.value === null && courseId) {
    updateUrl(`manage=${encodeURIComponent(courseId)}`, 'replace')
  }
}
const studentVerified = ref(false)
const currentRole = computed(() => studentVerified.value ? 'student' : selectedCourse.value?.role)

watch(selectedCourse, (course) => {
  if (!course && selectedCourseId.value !== null) closeCourse()
})

watch([coursesLoaded, courses, user], ([loaded, list, currentUserVal]) => {
  if (!loaded || !currentUserVal || studentCourseId.value !== null) return
  if (!pendingManageCourseId.value || selectedCourseId.value !== null) return
  const targetId = pendingManageCourseId.value
  pendingManageCourseId.value = null
  const found = list.find(item => item.id === targetId && (item.role === 'teacher' || item.role === 'ta'))
  if (found) {
    syncingHistory = true
    try {
      openCourse(found)
    } finally {
      syncingHistory = false
    }
  } else {
    pendingReviewVideoId.value = null
    updateUrl('', 'replace')
  }
})

function handleCourseVideosLoaded(list: CourseVideo[]): void {
  const targetVideoId = pendingReviewVideoId.value
  if (!targetVideoId || !selectedCourse.value) return
  pendingReviewVideoId.value = null
  const found = list.find(video => video.id === targetVideoId && video.status !== 'draft')
  syncingHistory = true
  try {
    if (found) {
      openReview(found)
    } else {
      updateUrl(`manage=${encodeURIComponent(selectedCourse.value.id)}`, 'replace')
    }
  } finally {
    syncingHistory = false
  }
}

function resetCourseSession(): void {
  studentVerified.value = false
  courseSessionId++
  resetDefaultCourseMemberPendingStore()
  resetDefaultFeedbackPendingStore()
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
  if (studentCourseId.value === null) void loadCourses()
}

function applyIdentity(identity: UserIdentity, revision?: string | null): void {
  resetCourseSession()
  clear()
  signIn(identity, revision)
  if (studentCourseId.value === null) void loadCourses()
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
  studentCourseId.value = null
  pendingManageCourseId.value = null
  pendingReviewVideoId.value = null
  reviewTarget.value = null
  if (window.location.search) updateUrl('', 'replace')
  signOut(message, revision)
  resetCourseSession()
  await nextTick()
  usernameInput.value?.focus()
}

async function submitLogout(): Promise<void> {
  if (loggingOut.value || !canLeaveCourse()) return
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
  reviewTarget.value = null
  selectCourse(course)
  openTitleDraft(course)
  if (!syncingHistory && studentCourseId.value === null) {
    updateUrl(`manage=${encodeURIComponent(course.id)}`, 'push')
  }
}

function closeCourse(): void {
  recoveryId++
  checkingAccess.value = false
  syncingHistory = true
  try {
    closeReview()
  } finally {
    syncingHistory = false
  }
  closeSelectedCourse()
  renameError.value = ''
  resetTitleDraft()
  if (studentCourseId.value === null && window.location.search && !pendingManageCourseId.value && !loggingOut.value && user.value) {
    updateUrl('', 'replace')
  }
}

function onPopState(): void {
  if (!user.value) {
    const loc = parseAppLocation(window.location.search)
    studentCourseId.value = loc.studentCourseId
    pendingManageCourseId.value = loc.manageCourseId
    pendingReviewVideoId.value = loc.reviewVideoId
    return
  }
  const loc = parseAppLocation(window.location.search)
  if (!canLeaveCourse()) {
    const current = studentCourseId.value !== null
      ? `course=${encodeURIComponent(studentCourseId.value)}`
      : reviewVideo.value && selectedCourseId.value
        ? `manage=${encodeURIComponent(selectedCourseId.value)}&review=${encodeURIComponent(reviewVideo.value.id)}`
        : selectedCourseId.value
          ? `manage=${encodeURIComponent(selectedCourseId.value)}`
          : ''
    updateUrl(current, 'push')
    return
  }
  syncingHistory = true
  try {
    studentCourseId.value = loc.studentCourseId
    if (loc.studentCourseId !== null) {
      closeCourse()
      return
    }
    if (!loc.manageCourseId) {
      closeCourse()
      return
    }
    if (selectedCourseId.value !== loc.manageCourseId) {
      const target = courses.value.find(item => item.id === loc.manageCourseId && (item.role === 'teacher' || item.role === 'ta'))
      if (target) {
        openCourse(target)
      } else {
        pendingManageCourseId.value = loc.manageCourseId
        void loadCourses()
        return
      }
    }
    if (!loc.reviewVideoId && reviewVideo.value) {
      closeReview()
      return
    }
    if (loc.reviewVideoId && reviewVideo.value?.id !== loc.reviewVideoId) {
      const cached = courseWorkspace.value?.getVideos() ?? []
      const match = cached.find(video => video.id === loc.reviewVideoId && video.status !== 'draft')
      if (match) {
        openReview(match)
      } else {
        pendingReviewVideoId.value = loc.reviewVideoId
      }
    }
  } finally {
    syncingHistory = false
  }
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
  window.addEventListener('popstate', onPopState)
})

onBeforeUnmount(() => {
  window.removeEventListener('pageshow', refreshRestoredPage)
  window.removeEventListener('storage', onSharedSessionChange)
  window.removeEventListener('popstate', onPopState)
})
</script>

<template>
  <AppHeader v-if="user" :username="user.username" :role="currentRole"
             :course-title="selectedCourse?.title"
             :student-page="studentCourseId !== null"
             :review-page="!!reviewVideo" :saving="!!savingId || !!reviewPanel?.saving || checkingAccess"
             :logging-out="loggingOut" @back="returnToCourses" @close-review="returnToCourseFromReview"
             @logout="submitLogout" />

  <main v-if="!user && sessionLoading" class="session-check" aria-busy="true">
    <div class="session-card" role="status">
      <Brand />
      <p class="state">正在检查登录状态…</p>
    </div>
  </main>

  <main v-else-if="!user" class="login">
    <div class="showcase">
      <Brand />
      <div class="sample">
        <p class="eyebrow">同济大学 · 课程视频智能检索平台</p>
        <h2>把连续的课堂录像，<br>变成可搜索的知识索引</h2>
        <p class="lead">语音识别生成时间轴字幕，语义分章与关键词直达讲解片段，辅助教师高效审核发布。</p>
        <LectureSample />
      </div>
    </div>
    <div class="login-body">
      <section class="panel" :aria-busy="loggingIn || recovering">
        <div class="panel-head">
          <h1>登录工作台</h1>
          <p class="hint">使用课程账号进入管理、审核或在线复习。</p>
        </div>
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
            <svg v-if="!loggingIn" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M5 12h14m-6-6 6 6-6 6"/>
            </svg>
          </button>
        </form>
        <DemoFill v-if="DemoFill && !loggingIn && !recovering" @select="selectDemo" />
      </section>
    </div>
  </main>

  <main v-else class="workspace" :class="{
    'student-workspace': studentCourseId !== null, 'review-workspace': !!reviewVideo,
    'course-workspace': selectedCourse && !reviewVideo,
  }">
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <StudentCourses v-if="studentCourseId !== null"
                    :key="user.id" :user-id="user.id" :course-id="studentCourseId" :is-current-session="isCurrentSession"
                    @verified="studentVerified = $event"
                    @session-expired="handleSessionExpired" />
    <p v-else-if="checkingAccess && reviewVideo" role="status" class="state">正在核对课程权限…</p>
    <ReviewWorkspace v-else-if="reviewVideo && selectedCourse && (currentRole === 'teacher' || currentRole === 'ta')"
      ref="reviewPanel" :key="reviewVideo.id" :video="reviewVideo" :teacher="currentRole === 'teacher'"
      :focus-target="reviewTarget"
      @close="closeReview()" @missing="closeReview(true)" @access-denied="handleCourseAccessDenied"
      @session-expired="handleSessionExpired" />
    <section v-else class="courses" aria-labelledby="courses-title" :aria-busy="coursesLoading || coursesRefreshing">
      <CourseWorkspace v-if="selectedCourse" ref="courseWorkspace"
                       :key="[user.id, selectedCourse.id, selectedCourse.role].join(':')"
                       :course="selectedCourse" :user-id="user.id" :role-just-checked="reviewNotice === 'denied'"
                       @review="openReview" @videos-loaded="handleCourseVideosLoaded"
                       @session-expired="handleSessionExpired"
                       @access-denied="handleCourseAccessDenied">
        <template #notice>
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
          <p v-if="reviewNotice" role="alert" class="error">
            {{ reviewNotice === 'denied' ? '当前账号已无权审核该视频。' : '视频已不可用，已重新读取视频列表。' }}
          </p>
        </template>
        <template #settings>
          <form class="course-name-form" @submit.prevent="submitRename(selectedCourse)">
            <h2>课程设置</h2>
            <div class="field">
              <label for="course-name">课程名称</label>
              <input id="course-name" v-model="editingTitle" maxlength="200" required :disabled="!!savingId">
            </div>
            <div v-if="titleChangedNotice" class="course-notice" role="status">
              <span>{{ titleChangedNotice }}</span>
              <button class="link" type="button" :disabled="!!savingId" @click="adoptLatestTitle">
                采用最新名称
              </button>
            </div>
            <p v-if="renameError" class="error" role="alert">{{ renameError }}</p>
            <button class="primary" type="submit" :disabled="!!savingId || !editingTitle.trim()">
              {{ savingId ? '保存中…' : '保存' }}
            </button>
          </form>
        </template>
      </CourseWorkspace>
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
  grid-template-columns: minmax(0, 56%) minmax(0, 1fr);
  min-height: 100svh;
  background: var(--paper);
}
.showcase {
  position: relative;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  background-color: var(--canvas);
  background-image: radial-gradient(rgba(17, 24, 39, 0.08) 1px, transparent 1px);
  background-size: 22px 22px;
  border-right: 1px solid var(--rule);
  padding: var(--s10) clamp(var(--s6), 5vw, 72px) var(--s10);
}
.sample {
  margin-block: auto;
  padding-top: var(--s8);
  max-width: 580px;
}
.eyebrow {
  font-size: var(--text-xs);
  font-weight: 600;
  color: var(--accent);
  letter-spacing: .04em;
  margin-bottom: var(--s3);
}
.sample h2 {
  font-size: var(--text-display);
  line-height: 1.18;
  letter-spacing: -.035em;
  color: var(--ink);
}
.lead {
  margin-top: var(--s3);
  color: var(--muted);
  font-size: var(--text-base);
  line-height: 1.6;
  max-width: 44ch;
}
.login-body {
  display: grid;
  place-items: center;
  padding: var(--s10) clamp(var(--s6), 4vw, var(--s12));
  background: var(--paper);
}
.panel {
  width: min(100%, 368px);
}
.panel-head {
  display: grid;
  gap: var(--s2);
  margin-bottom: var(--s8);
}
.panel h1 { font-size: 1.75rem; }
.form { display: grid; gap: var(--s5); --control-height: 44px; }
.form .primary { margin-top: var(--s1); font-size: var(--text-base); }
.form input { padding-inline: var(--s4); }
.outage {
  position: sticky;
  bottom: var(--s4);
  margin: 0 auto;
  width: max-content;
  max-width: 95%;
  box-shadow: var(--shadow-popover);
  z-index: 40;
}
.outage .link { margin-left: var(--s3); }
.session-check {
  min-height: 100svh;
  display: grid;
  place-items: center;
  padding: var(--s6);
  background: var(--canvas);
}
.session-card {
  display: grid;
  justify-items: center;
  gap: var(--s3);
  padding: var(--s8) var(--s10);
  background: var(--paper);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-card);
}
.workspace { width: var(--content-width); margin: auto; padding-block: var(--s10); }
.workspace.review-workspace { width: min(1580px, 96%); padding-block: var(--s4); }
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
.workspace.course-workspace { padding-block: var(--s6) var(--s8); }
.course-name-form {
  display: grid;
  gap: var(--s5);
  grid-template-columns: minmax(0, 1fr);
  background: var(--paper);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-card);
  padding: var(--s6);
}
.course-name-form .field { max-width: 36rem; }
.course-name-form > button { justify-self: start; }
.workspace .error { margin-block: var(--s4); }
.course-name-form .error { margin: 0; }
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
  .showcase {
    min-height: auto;
    border-right: none;
    border-bottom: 1px solid var(--rule);
    padding: var(--s5) 6vw;
  }
  .sample { margin: var(--s4) 0 0; padding: 0; }
  .sample h2 { font-size: 1.375rem; letter-spacing: -.02em; }
  .sample .lead, .sample .studio-preview { display: none; }
  .login-body { padding: var(--s8) 6vw; align-items: start; }
}
@media (max-width: 700px) {
  .workspace { padding-block: var(--s6); }
  .workspace.student-workspace { width: 100%; padding: 0 0 var(--s6); }
  .workspace.student-workspace > .error { margin: var(--s3); }
  .workspace.course-workspace { padding-block: var(--s5); }
  .course-name-form { padding: var(--s4); }
}
@media (max-width: 700px) {
  .workspace.review-workspace { width: 100%; padding: 0 0 var(--s4); }
}
@media (min-width: 961px) and (max-height: 650px) {
  .workspace.review-workspace { padding-block: var(--s2); }
}
</style>
