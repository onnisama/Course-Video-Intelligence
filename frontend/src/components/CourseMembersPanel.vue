<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  ApiError,
  type CourseRole,
  type GrantableCourseRole,
  grantCourseMember,
  listCourseMembers,
  lookupCourseMemberAccount,
  revokeCourseMember,
} from '../api'
import { roleLabel } from '../courseList'
import { defaultCourseMemberPendingStore, useCourseMembersManager } from '../courseMemberList'
import { analyzeBatchMemberGrants, parseBatchUsernames, type BatchMemberRoleChange } from '../learningHelpers'

const props = defineProps<{ courseId?: string }>()

const dateFormatter = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
const queryCourseId = new URLSearchParams(window.location.search).get('courseId')?.trim() ?? ''
const courseIdInput = ref(props.courseId?.trim() || queryCourseId)

type ErrorContext = 'load' | 'lookup' | 'grant' | 'revoke'

function errorMessage(failure: unknown, context: ErrorContext): string {
  if (!(failure instanceof ApiError)) return '暂时无法连接后端服务，请检查网络后重试。'
  if (failure.code === 'USER_NOT_FOUND') return '账号不存在或已停用，请确认账号名。'
  if (failure.code === 'MEMBER_NOT_FOUND') return '该账号已不是本课程成员，请刷新列表后重试。'
  if (failure.code === 'CANNOT_MODIFY_TEACHER_ROLE') return '教师角色受保护，不能在成员管理中修改或撤销。'
  if (failure.code === 'FORBIDDEN') return '没有该课程的成员管理权限，或课程不存在。'
  if (failure.code === 'ORIGIN_FORBIDDEN') return '请求来源校验失败，请刷新页面后重试。'
  if (failure.code === 'AUTH_REQUIRED' || failure.status === 401) return '登录状态已失效，请重新登录。'
  if (failure.code === 'COURSE_UNAVAILABLE' || failure.status === 503) return '课程服务暂不可用，请稍后重试。'
  if (failure.code === 'INVALID_REQUEST' || failure.status === 422) {
    if (context === 'load') return '课程 ID 格式不正确，请使用有效的 UUID。'
    if (context === 'lookup') return '账号名需为 1 到 128 个字符。'
    return '请求参数不合法，请检查账号名和角色。'
  }
  if (failure.status === 403) return '没有该课程的成员管理权限，或课程不存在。'
  if (failure.status === 404) return context === 'revoke' ? '目标账号不是本课程成员。' : '目标账号不存在或已停用。'
  return '操作失败，请稍后重试。'
}

const {
  activeCourseId,
  members,
  loading,
  hasLoaded,
  loadError,
  refreshError,
  refreshing,
  actionError,
  notice,
  lookupLoading,
  grantLoading,
  lookupResult,
  lookupError,
  memberBusyId,
  confirmingRevokeId,
  accountName,
  selectedRole,
  loadCourse,
  reset,
  lookupAccount,
  submitGrant,
  changeRole,
  revokeMember,
  retryRefresh,
  clearLookup,
  isMemberPending,
} = useCourseMembersManager({
  listMembers: listCourseMembers,
  lookupAccount: lookupCourseMemberAccount,
  grantMember: grantCourseMember,
  revokeMember: revokeCourseMember,
  formatError: errorMessage,
  isUserNotFound: (failure) => failure instanceof ApiError && failure.code === 'USER_NOT_FOUND',
  isMemberNotFound: (failure) => failure instanceof ApiError && failure.code === 'MEMBER_NOT_FOUND',
  isMemberStaleError: (failure) => failure instanceof ApiError
    && (failure.code === 'MEMBER_NOT_FOUND' || failure.code === 'CANNOT_MODIFY_TEACHER_ROLE'),
  roleLabel,
  pendingStore: defaultCourseMemberPendingStore,
})

const hasFixedCourse = computed(() => Boolean(props.courseId?.trim()))
const nonTeacherMembers = computed(() => members.value.filter((member) => member.role !== 'teacher'))
const memberSearch = ref('')
const roleFilter = ref<'all' | CourseRole>('all')
const confirmingRoleChangeId = ref<string | null>(null)
const grantMode = ref<'single' | 'batch'>('single')
const batchInput = ref('')
const batchRole = ref<GrantableCourseRole>('student')
const batchRunning = ref(false)
const batchResults = ref<{ username: string; status: 'ok' | 'fail'; message: string }[]>([])
const batchConfirmChanges = ref<BatchMemberRoleChange[]>([])
const batchProtectedTeachers = ref<string[]>([])

const roleCounts = computed(() => {
  let teacher = 0
  let ta = 0
  let student = 0
  for (const m of members.value) {
    if (m.role === 'teacher') teacher += 1
    else if (m.role === 'ta') ta += 1
    else student += 1
  }
  return { total: members.value.length, teacher, ta, student }
})

const filteredMembers = computed(() => {
  const needle = memberSearch.value.trim().toLowerCase()
  return members.value.filter((member) => {
    if (roleFilter.value !== 'all' && member.role !== roleFilter.value) return false
    if (needle && !member.username.toLowerCase().includes(needle)) return false
    return true
  })
})

const hasMemberFilter = computed(() => roleFilter.value !== 'all' || Boolean(memberSearch.value.trim()))
const batchUsernames = computed(() => parseBatchUsernames(batchInput.value))

function clearMemberFilters(): void {
  memberSearch.value = ''
  roleFilter.value = 'all'
}

async function confirmRoleSwitch(member: typeof members.value[number]): Promise<void> {
  confirmingRoleChangeId.value = null
  await changeRole(member, alternateRole(member.role))
}

function clearBatchConfirm(): void {
  batchConfirmChanges.value = []
  batchProtectedTeachers.value = []
}

watch([batchInput, batchRole], () => {
  clearBatchConfirm()
})

async function submitBatchGrant(confirmed = false): Promise<void> {
  const courseId = activeCourseId.value
  const list = batchUsernames.value
  if (!courseId || !list.length || batchRunning.value) return
  if (!confirmed) {
    const analysis = analyzeBatchMemberGrants(list, members.value, batchRole.value)
    if (analysis.roleChanges.length > 0 || analysis.protectedTeachers.length > 0) {
      batchConfirmChanges.value = analysis.roleChanges
      batchProtectedTeachers.value = analysis.protectedTeachers
      return
    }
  }
  clearBatchConfirm()
  batchRunning.value = true
  batchResults.value = []
  let succeeded = 0
  try {
    for (const username of list) {
      const existingTeacher = members.value.find(
        member => member.role === 'teacher' && member.username.toLowerCase() === username.toLowerCase(),
      )
      if (existingTeacher) {
        batchResults.value.push({
          username: existingTeacher.username,
          status: 'fail',
          message: '教师角色受保护，已跳过',
        })
        continue
      }
      try {
        const identity = await lookupCourseMemberAccount(courseId, username)
        await grantCourseMember(courseId, identity.id, batchRole.value)
        succeeded += 1
        batchResults.value.push({
          username: identity.username,
          status: 'ok',
          message: `已授予${roleLabel(batchRole.value)}`,
        })
      } catch (failure) {
        batchResults.value.push({
          username,
          status: 'fail',
          message: errorMessage(failure, 'grant'),
        })
      }
    }
    if (succeeded > 0) {
      await loadCourse(courseId)
      if (succeeded === list.length) batchInput.value = ''
    }
  } finally {
    batchRunning.value = false
  }
}

function alternateRole(role: CourseRole): GrantableCourseRole {
  return role === 'student' ? 'ta' : 'student'
}

function alternateRoleLabel(role: CourseRole): string {
  return role === 'student' ? '转为助教' : '转为学生'
}

function formatDate(value: string): string {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '—' : dateFormatter.format(date)
}

function submitCourse(): void {
  void loadCourse(props.courseId?.trim() || courseIdInput.value)
}

watch(accountName, (value) => {
  if (lookupResult.value && value.trim() !== lookupResult.value.username) {
    clearLookup()
  }
})

watch(() => props.courseId, (value) => {
  const courseId = value?.trim()
  if (!courseId) {
    reset()
    courseIdInput.value = ''
    return
  }
  courseIdInput.value = courseId
  void loadCourse(courseId)
})

onMounted(() => {
  if (courseIdInput.value.trim()) void loadCourse(courseIdInput.value)
})

onBeforeUnmount(() => {
  reset()
})
</script>

<template>
  <section
    class="members"
    aria-labelledby="course-members-title"
    :aria-busy="loading || refreshing || grantLoading || lookupLoading || memberBusyId !== null"
  >
    <header class="members-head">
      <div>
        <h2 id="course-members-title">课程成员</h2>
        <p>按账号授予学生或助教权限，也可以调整已有成员的角色。</p>
      </div>
      <div v-if="hasLoaded && hasFixedCourse" class="role-summary tabular" role="status">
        <span>共 <strong>{{ roleCounts.total }}</strong> 人</span>
        <span>教师 {{ roleCounts.teacher }}</span>
        <span>助教 {{ roleCounts.ta }}</span>
        <span>学生 {{ roleCounts.student }}</span>
      </div>
      <p v-else-if="activeCourseId && !hasFixedCourse" class="course-ref">
        课程 <code>{{ activeCourseId }}</code>
      </p>
    </header>

    <form v-if="!hasFixedCourse" class="course-form" @submit.prevent="submitCourse">
      <div class="field">
        <label for="course-id">课程 ID</label>
        <input
          id="course-id"
          v-model="courseIdInput"
          name="courseId"
          autocomplete="off"
          spellcheck="false"
          placeholder="例如 3b241101-e2bb-4255-8caf-4136c566a962"
          :disabled="loading"
        >
        <p class="hint">也可在地址后添加 <code>?courseId=…</code> 直接进入课程。</p>
      </div>
      <button class="secondary" type="submit" :disabled="loading || !courseIdInput.trim()">
        {{ loading ? '正在加载…' : '加载课程' }}
      </button>
    </form>

    <p v-if="loading" class="state" role="status">正在加载课程成员…</p>

    <template v-else>
      <p v-if="loadError" class="error" role="alert">{{ loadError }}</p>

      <template v-else-if="hasLoaded">
        <p v-if="members.length === 0" class="state">该课程暂无成员记录。</p>
        <template v-else>
          <p v-if="nonTeacherMembers.length === 0" class="state state-compact">
            当前仅教师可管理本课程，尚未添加助教或学生。
          </p>

          <div class="member-toolbar" role="search" aria-label="筛选课程成员">
            <input
              v-model="memberSearch"
              class="member-search"
              type="search"
              aria-label="按账号名搜索成员"
              placeholder="搜索成员账号名…"
            >
            <div class="role-chips" role="group" aria-label="按角色筛选">
              <button
                v-for="item in ([
                  { id: 'all', label: `全部 ${roleCounts.total}` },
                  { id: 'teacher', label: `教师 ${roleCounts.teacher}` },
                  { id: 'ta', label: `助教 ${roleCounts.ta}` },
                  { id: 'student', label: `学生 ${roleCounts.student}` },
                ] as const)"
                :key="item.id"
                type="button"
                class="role-chip tabular"
                :aria-pressed="roleFilter === item.id"
                @click="roleFilter = item.id"
              >{{ item.label }}</button>
            </div>
          </div>

          <div v-if="filteredMembers.length === 0" class="state state-compact filter-empty" role="status">
            <span>当前筛选条件下没有匹配的成员。</span>
            <button v-if="hasMemberFilter" type="button" class="link" @click="clearMemberFilters">清除筛选</button>
          </div>

          <div v-else class="table-wrap">
            <table>
              <caption class="visually-hidden">课程成员列表</caption>
              <thead>
                <tr>
                  <th scope="col">账号名</th>
                  <th scope="col">角色</th>
                  <th scope="col">授权时间</th>
                  <th scope="col">操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="member in filteredMembers" :key="member.userId">
                  <td class="username">{{ member.username }}</td>
                  <td>
                    <span class="badge" :data-role="member.role">{{ roleLabel(member.role) }}</span>
                  </td>
                  <td><time :datetime="member.createdAt">{{ formatDate(member.createdAt) }}</time></td>
                  <td class="actions">
                    <span v-if="member.role === 'teacher'" class="protected">教师角色不可修改或撤销</span>
                    <template v-else-if="confirmingRevokeId === member.userId">
                      <span class="confirm-copy">确认撤销？</span>
                      <button
                        class="secondary danger"
                        type="button"
                        :disabled="memberBusyId !== null || isMemberPending(member)"
                        @click="revokeMember(member)"
                      >
                        {{ memberBusyId === member.userId ? '正在撤销…' : '确认撤销' }}
                      </button>
                      <button
                        class="secondary"
                        type="button"
                        :disabled="memberBusyId !== null || isMemberPending(member)"
                        @click="confirmingRevokeId = null"
                      >
                        取消
                      </button>
                    </template>
                    <template v-else-if="confirmingRoleChangeId === member.userId">
                      <span class="confirm-copy">确认{{ alternateRoleLabel(member.role) }}？</span>
                      <button
                        class="secondary"
                        type="button"
                        :disabled="memberBusyId !== null || isMemberPending(member)"
                        @click="confirmRoleSwitch(member)"
                      >
                        {{ memberBusyId === member.userId ? '处理中…' : '确认' }}
                      </button>
                      <button
                        class="secondary"
                        type="button"
                        :disabled="memberBusyId !== null || isMemberPending(member)"
                        @click="confirmingRoleChangeId = null"
                      >
                        取消
                      </button>
                    </template>
                    <template v-else>
                      <button
                        class="secondary"
                        type="button"
                        :disabled="memberBusyId !== null || isMemberPending(member)"
                        @click="confirmingRoleChangeId = member.userId"
                      >
                        {{ memberBusyId === member.userId || isMemberPending(member) ? '处理中…' : alternateRoleLabel(member.role) }}
                      </button>
                      <button
                        class="secondary danger"
                        type="button"
                        :disabled="memberBusyId !== null || isMemberPending(member)"
                        @click="confirmingRoleChangeId = null; confirmingRevokeId = member.userId"
                      >
                        撤销权限
                      </button>
                    </template>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>

        <div v-if="actionError || refreshError" class="feedback-stack">
          <p v-if="actionError" class="error" role="alert">{{ actionError }}</p>
          <div v-if="refreshError" class="error error-refresh" role="alert">
            <p>{{ refreshError }}</p>
            <button
              class="secondary"
              type="button"
              :disabled="refreshing || loading"
              @click="retryRefresh"
            >
              {{ refreshing ? '正在刷新…' : '重新刷新' }}
            </button>
          </div>
        </div>
        <p v-if="notice" class="notice" role="status">{{ notice }}</p>

        <section class="grant-panel" aria-labelledby="grant-title">
          <div class="grant-head">
            <div>
              <h3 id="grant-title">添加或更新成员</h3>
              <p>{{ grantMode === 'single' ? '输入完整账号名。可以直接授予，也可以先查询账号确认身份。' : '粘贴多个账号名（支持换行、逗号、顿号或空格分隔），系统将逐个核对并授予角色。' }}</p>
            </div>
            <div class="mode-switch" role="group" aria-label="添加方式">
              <button type="button" :aria-pressed="grantMode === 'single'" @click="grantMode = 'single'">单个添加</button>
              <button type="button" :aria-pressed="grantMode === 'batch'" @click="grantMode = 'batch'">批量粘贴</button>
            </div>
          </div>

          <form v-if="grantMode === 'single'" class="grant-form" @submit.prevent="submitGrant()">
            <div class="field">
              <label for="member-username">目标账号名</label>
              <input
                id="member-username"
                v-model="accountName"
                name="username"
                autocomplete="off"
                spellcheck="false"
                maxlength="128"
                placeholder="输入完整账号名"
                :disabled="grantLoading || lookupLoading"
              >
            </div>
            <div class="field">
              <label for="member-role">角色</label>
              <select
                id="member-role"
                v-model="selectedRole"
                name="role"
                :disabled="grantLoading || lookupLoading"
              >
                <option value="student">学生</option>
                <option value="ta">助教</option>
              </select>
            </div>
            <div class="grant-actions">
              <button
                class="secondary"
                type="button"
                :disabled="lookupLoading || grantLoading || !accountName.trim()"
                @click="lookupAccount()"
              >
                {{ lookupLoading ? '正在查询…' : '查询账号' }}
              </button>
              <button
                class="primary"
                type="submit"
                :disabled="grantLoading || lookupLoading || !accountName.trim()"
              >
                {{ grantLoading ? '正在授予…' : '授予权限' }}
              </button>
            </div>
          </form>

          <form v-else class="batch-form" @submit.prevent="submitBatchGrant()">
            <div class="field">
              <label for="batch-usernames">账号列表（已识别 {{ batchUsernames.length }} 个）</label>
              <textarea
                id="batch-usernames"
                v-model="batchInput"
                rows="3"
                placeholder="例如：stu_01, stu_02&#10;stu_03"
                :disabled="batchRunning"
              />
            </div>
            <div class="batch-controls">
              <div class="field">
                <label for="batch-role">统一授予角色</label>
                <select id="batch-role" v-model="batchRole" :disabled="batchRunning">
                  <option value="student">学生</option>
                  <option value="ta">助教</option>
                </select>
              </div>
              <button class="primary" type="submit" :disabled="batchRunning || !batchUsernames.length">
                {{ batchRunning ? '正在批量授予…' : `批量授予（${batchUsernames.length}）` }}
              </button>
            </div>
          </form>

          <div v-if="grantMode === 'batch' && (batchConfirmChanges.length || batchProtectedTeachers.length)" class="batch-confirm" role="alert">
            <p v-if="batchConfirmChanges.length">
              以下 {{ batchConfirmChanges.length }} 位已有成员将变更角色，确认继续吗？
            </p>
            <ul v-if="batchConfirmChanges.length">
              <li v-for="change in batchConfirmChanges" :key="change.username">
                <strong>{{ change.username }}</strong>：{{ roleLabel(change.fromRole) }} → {{ roleLabel(change.toRole) }}
              </li>
            </ul>
            <p v-if="batchProtectedTeachers.length" class="hint">
              受保护教师账号将被跳过：{{ batchProtectedTeachers.join('、') }}
            </p>
            <div class="batch-confirm-actions">
              <button class="primary" type="button" :disabled="batchRunning" @click="submitBatchGrant(true)">
                {{ batchConfirmChanges.length ? '确认批量授予并变更角色' : '跳过教师并继续授予' }}
              </button>
              <button class="secondary" type="button" :disabled="batchRunning" @click="clearBatchConfirm">取消</button>
            </div>
          </div>

          <ul v-if="grantMode === 'batch' && batchResults.length" class="batch-results" aria-label="批量授予结果">
            <li v-for="entry in batchResults" :key="entry.username" :class="entry.status">
              <strong>{{ entry.username }}</strong>
              <span>{{ entry.message }}</span>
            </li>
          </ul>

          <p v-if="grantMode === 'single' && lookupError" class="error" role="alert">{{ lookupError }}</p>
          <div v-if="grantMode === 'single' && lookupResult" class="lookup-result" role="status">
            <span>已匹配账号</span>
            <strong>{{ lookupResult.username }}</strong>
            <code>{{ lookupResult.id }}</code>
          </div>
        </section>
      </template>

      <p v-else class="state">尚未选择课程。输入课程 ID 后加载成员。</p>
    </template>
  </section>
</template>

<style scoped>
.members {
  border: var(--border);
  border-radius: var(--radius-lg);
  background: var(--paper);
  box-shadow: var(--shadow);
  padding: var(--s6);
}

.members-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 1.5rem;
  margin-block-end: 1.5rem;
}

.members-head h2 {
  margin: 0;
  font-size: var(--text-xl);
  line-height: 1.1;
  letter-spacing: -.03em;
}

.members-head p,
.grant-head p {
  margin: .55rem 0 0;
  max-width: 62ch;
  color: var(--muted);
  font-size: var(--text-sm);
  line-height: 1.6;
}

.course-ref {
  flex: none;
  margin: 0;
  max-width: 24rem;
  color: var(--muted);
  font-size: var(--text-xs);
  line-height: 1.5;
  overflow-wrap: anywhere;
  text-align: right;
}

code {
  font-family: var(--mono);
  font-size: .92em;
}

.course-form,
.grant-form {
  display: grid;
  gap: 1rem;
  align-items: end;
}

.course-form {
  grid-template-columns: minmax(0, 1fr) auto;
  margin-block-end: 1.5rem;
  padding-block-end: 1.5rem;
  border-block-end: var(--border);
}

.danger { color: var(--error); }

.state,
.notice,
.error {
  margin: 0 0 1rem;
  font-size: var(--text-sm);
  line-height: 1.55;
}

.state {
  padding: 1rem;
  border: var(--border);
  background: var(--paper);
  color: var(--muted);
}

.state-compact {
  padding: .7rem .85rem;
  margin-block-end: 1rem;
}

.notice {
  padding: .7rem .85rem;
  border: var(--border);
  border-block-start: 3px solid var(--accent);
  background: var(--paper);
}

.feedback-stack {
  display: grid;
  gap: .5rem;
  margin-block-end: 1rem;
}

.feedback-stack .error {
  margin-block-end: 0;
}

.error-refresh {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: .6rem .9rem;
}

.error-refresh p {
  margin: 0;
  flex: 1 1 16rem;
}

.table-wrap {
  margin-block-end: var(--s5);
  border-radius: var(--radius);
  background: var(--paper);
  box-shadow: var(--shadow-card);
}

table {
  width: 100%;
  border-spacing: 0;
  font-size: var(--text-sm);
}

th,
td {
  padding: .8rem .9rem;
  border-block-end: var(--border);
  text-align: start;
  vertical-align: middle;
}

th {
  background: var(--surface);
  color: var(--muted);
  font-size: var(--text-xs);
  font-weight: 700;
  letter-spacing: .06em;
  text-transform: uppercase;
}
th:first-child { border-top-left-radius: var(--radius); }
th:last-child { border-top-right-radius: var(--radius); }

tbody tr:last-child td {
  border-block-end: 0;
}

.username {
  font-weight: 700;
  max-width: 16rem;
  overflow-wrap: anywhere;
}

.actions {
  white-space: nowrap;
}

.actions button + button,
.actions .confirm-copy + button {
  margin-inline-start: .4rem;
}

.protected,
.confirm-copy {
  color: var(--muted);
  font-size: var(--text-xs);
}

.confirm-copy {
  font-weight: 700;
}

.grant-panel {
  padding-block-start: var(--s1);
}

.grant-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--s3);
}
.grant-head h3 {
  margin: 0;
  font-size: var(--text-lg);
}
.role-summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
  padding: 6px 12px;
  border-radius: var(--pill);
  background: var(--canvas);
  box-shadow: inset 0 0 0 1px var(--rule);
  color: var(--muted);
  font-size: var(--text-xs);
}
.role-summary strong { color: var(--ink); }
.member-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--s3);
  margin-block-end: var(--s3);
}
.member-search {
  max-width: 260px;
  min-height: 36px;
  font-size: var(--text-sm);
}
.role-chips, .mode-switch {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px;
  border-radius: var(--radius);
  background: var(--canvas);
  box-shadow: inset 0 0 0 1px var(--rule);
}
.role-chip, .mode-switch button {
  padding: 5px 10px;
  border-radius: var(--radius-sm);
  font-size: var(--text-xs);
  font-weight: 600;
  color: var(--muted);
  white-space: nowrap;
}
.role-chip[aria-pressed="true"], .mode-switch button[aria-pressed="true"] {
  background: var(--paper);
  color: var(--accent);
  box-shadow: 0 1px 2px rgba(17, 24, 39, 0.08);
}
.filter-empty {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--s2);
}
.batch-form {
  display: grid;
  gap: var(--s3);
  margin-block-start: 1rem;
}
.batch-form textarea {
  font: inherit;
  font-size: var(--text-sm);
  color: inherit;
  padding: var(--s2) var(--s3);
  border: 1px solid var(--control-line);
  border-radius: var(--radius);
  resize: vertical;
}
.batch-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: var(--s3);
}
.batch-results {
  list-style: none;
  margin: var(--s3) 0 0;
  padding: 0;
  display: grid;
  gap: 4px;
  font-size: var(--text-xs);
}
.batch-results li {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding: 6px 10px;
  border-radius: var(--radius-sm);
}
.batch-results li.ok { background: var(--success-soft); color: var(--success); }
.batch-results li.fail { background: var(--error-soft); color: var(--error); }
.batch-confirm {
  margin-top: var(--s3);
  padding: var(--s3) var(--s4);
  border-radius: var(--radius);
  background: var(--warning-soft);
  color: var(--warning);
  font-size: var(--text-xs);
  display: grid;
  gap: var(--s2);
}
.batch-confirm ul {
  margin: 0;
  padding-left: 1.25rem;
  color: var(--ink);
  display: grid;
  gap: 2px;
}
.batch-confirm-actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--s2);
}

.grant-form {
  grid-template-columns: minmax(0, 1.4fr) minmax(9rem, .6fr) auto;
  margin-block-start: 1rem;
}

.grant-actions {
  display: flex;
  gap: .5rem;
}

.lookup-result {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: .4rem .75rem;
  margin-block-start: 1rem;
  padding: .7rem .85rem;
  border: var(--border);
  background: var(--paper);
  font-size: var(--text-sm);
}

.lookup-result span {
  color: var(--muted);
}

.lookup-result code {
  width: 100%;
  color: var(--muted);
  overflow-wrap: anywhere;
}

.visually-hidden {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

@media (max-width: 54rem) {
  .members { padding: var(--s4); }
  .table-wrap { border-inline: 0; border-radius: 0; }
  table, tbody { display: block; }
  thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  tbody tr {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    gap: var(--s2);
    align-items: center;
    padding-block: var(--s3);
  }
  tbody tr + tr { border-block-start: var(--border); }
  td { border: none; padding: 0; }
  td:nth-child(3), .actions { grid-column: 1 / -1; }
  td time { font-size: var(--text-xs); color: var(--muted); }
  td time::before { content: '授权于 '; }
  .actions { display: flex; flex-wrap: wrap; gap: var(--s2); align-items: center; white-space: normal; }
  .actions button + button, .actions .confirm-copy + button { margin-inline-start: 0; }
  .actions button { padding-inline: var(--s3); }
  .members-head {
    display: block;
  }

  .course-ref {
    margin-block-start: .75rem;
    text-align: start;
  }

  .grant-form {
    grid-template-columns: 1fr;
  }

  .grant-actions {
    flex-wrap: wrap;
  }
}

@media (max-width: 38rem) {
  .course-form {
    grid-template-columns: 1fr;
  }
}
</style>
