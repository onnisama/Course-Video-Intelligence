<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import {
  ApiError,
  type CourseMember,
  type CourseRole,
  type GrantableCourseRole,
  type UserIdentity,
  grantCourseMember,
  listCourseMembers,
  lookupCourseMemberAccount,
  revokeCourseMember,
} from '../api'

const props = defineProps<{ courseId?: string }>()

const ROLE_LABELS: Record<CourseRole, string> = {
  teacher: '教师',
  ta: '助教',
  student: '学生',
}

const dateFormatter = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
const queryCourseId = new URLSearchParams(window.location.search).get('courseId')?.trim() ?? ''
const courseIdInput = ref(props.courseId?.trim() || queryCourseId)
const activeCourseId = ref('')
const members = ref<CourseMember[]>([])
const loading = ref(false)
const hasLoaded = ref(false)
const loadError = ref('')
const actionError = ref('')
const notice = ref('')
const lookupLoading = ref(false)
const grantLoading = ref(false)
const lookupResult = ref<UserIdentity | null>(null)
const lookupError = ref('')
const accountName = ref('')
const selectedRole = ref<GrantableCourseRole>('student')
const memberBusyId = ref<string | null>(null)
const confirmingRevokeId = ref<string | null>(null)
let requestVersion = 0

const hasFixedCourse = computed(() => Boolean(props.courseId?.trim()))
const nonTeacherMembers = computed(() => members.value.filter((member) => member.role !== 'teacher'))

function roleLabel(role: CourseRole): string {
  return ROLE_LABELS[role]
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

async function loadCourse(): Promise<void> {
  const courseId = props.courseId?.trim() || courseIdInput.value.trim()
  if (!courseId) {
    loadError.value = '请输入课程 ID。'
    return
  }

  const version = ++requestVersion
  loading.value = true
  lookupLoading.value = false
  grantLoading.value = false
  loadError.value = ''
  actionError.value = ''
  notice.value = ''
  lookupError.value = ''
  lookupResult.value = null
  confirmingRevokeId.value = null
  activeCourseId.value = courseId

  try {
    const items = await listCourseMembers(courseId)
    if (version !== requestVersion) return
    members.value = items
    hasLoaded.value = true
  } catch (failure) {
    if (version !== requestVersion) return
    members.value = []
    hasLoaded.value = false
    loadError.value = errorMessage(failure, 'load')
  } finally {
    if (version === requestVersion) loading.value = false
  }
}

async function refreshMembers(): Promise<boolean> {
  const courseId = activeCourseId.value
  if (!courseId) return false
  const version = requestVersion
  try {
    const items = await listCourseMembers(courseId)
    if (version !== requestVersion) return false
    members.value = items
    hasLoaded.value = true
    return true
  } catch (failure) {
    if (version === requestVersion) actionError.value = errorMessage(failure, 'load')
    return false
  }
}

async function lookupAccount(): Promise<void> {
  const username = accountName.value.trim()
  if (!username) {
    lookupError.value = '请输入要查询的账号名。'
    return
  }

  const version = requestVersion
  lookupLoading.value = true
  lookupError.value = ''
  lookupResult.value = null
  actionError.value = ''
  notice.value = ''
  try {
    const result = await lookupCourseMemberAccount(activeCourseId.value, username)
    if (version !== requestVersion) return
    lookupResult.value = result
    notice.value = `已找到账号 ${lookupResult.value.username}`
  } catch (failure) {
    if (version === requestVersion) lookupError.value = errorMessage(failure, 'lookup')
  } finally {
    if (version === requestVersion) lookupLoading.value = false
  }
}

async function submitGrant(): Promise<void> {
  const username = accountName.value.trim()
  if (!username) {
    lookupError.value = '请输入目标账号名。'
    return
  }
  const courseId = activeCourseId.value
  if (!courseId) {
    actionError.value = '请先加载课程。'
    return
  }

  const version = requestVersion
  const role = selectedRole.value
  grantLoading.value = true
  lookupError.value = ''
  actionError.value = ''
  notice.value = ''
  try {
    const found = lookupResult.value?.username === username
      ? lookupResult.value
      : await lookupCourseMemberAccount(courseId, username)
    if (version !== requestVersion) return
    lookupResult.value = found
    const mutation = await grantCourseMember(courseId, found.id, role)
    if (version !== requestVersion) return
    notice.value = mutation.created
      ? `已为 ${mutation.member.username} 授予${ROLE_LABELS[role]}权限`
      : `已将 ${mutation.member.username} 调整为${ROLE_LABELS[role]}权限`
    accountName.value = ''
    lookupResult.value = null
    await refreshMembers()
  } catch (failure) {
    if (version !== requestVersion) return
    if (failure instanceof ApiError && failure.code === 'USER_NOT_FOUND') {
      lookupError.value = errorMessage(failure, 'lookup')
    } else {
      actionError.value = errorMessage(failure, 'grant')
    }
  } finally {
    if (version === requestVersion) grantLoading.value = false
  }
}

async function changeRole(member: CourseMember, role: GrantableCourseRole): Promise<void> {
  if (memberBusyId.value || member.role === role) return
  memberBusyId.value = member.userId
  actionError.value = ''
  notice.value = ''
  lookupError.value = ''
  confirmingRevokeId.value = null
  try {
    await grantCourseMember(activeCourseId.value, member.userId, role)
    notice.value = `已将 ${member.username} 调整为${ROLE_LABELS[role]}权限`
    await refreshMembers()
  } catch (failure) {
    actionError.value = errorMessage(failure, 'grant')
  } finally {
    memberBusyId.value = null
  }
}

async function revokeMember(member: CourseMember): Promise<void> {
  if (memberBusyId.value) return
  memberBusyId.value = member.userId
  actionError.value = ''
  notice.value = ''
  lookupError.value = ''
  try {
    await revokeCourseMember(activeCourseId.value, member.userId)
    confirmingRevokeId.value = null
    notice.value = `已撤销 ${member.username} 的课程权限`
    await refreshMembers()
  } catch (failure) {
    actionError.value = errorMessage(failure, 'revoke')
    if (failure instanceof ApiError && (failure.code === 'MEMBER_NOT_FOUND' || failure.code === 'CANNOT_MODIFY_TEACHER_ROLE')) {
      await refreshMembers()
    }
  } finally {
    memberBusyId.value = null
  }
}

watch(accountName, (value) => {
  if (lookupResult.value && value.trim() !== lookupResult.value.username) {
    lookupResult.value = null
    lookupError.value = ''
  }
})

watch(() => props.courseId, (value) => {
  const courseId = value?.trim()
  if (!courseId) {
    requestVersion += 1
    courseIdInput.value = ''
    activeCourseId.value = ''
    members.value = []
    loading.value = false
    hasLoaded.value = false
    loadError.value = ''
    actionError.value = ''
    notice.value = ''
    lookupLoading.value = false
    grantLoading.value = false
    memberBusyId.value = null
    lookupError.value = ''
    lookupResult.value = null
    confirmingRevokeId.value = null
    return
  }
  courseIdInput.value = courseId
  void loadCourse()
})

onMounted(() => {
  if (courseIdInput.value.trim()) void loadCourse()
})

onBeforeUnmount(() => {
  requestVersion += 1
  members.value = []
  lookupResult.value = null
  confirmingRevokeId.value = null
})
</script>

<template>
  <section
    class="members"
    aria-labelledby="course-members-title"
    :aria-busy="loading || grantLoading || lookupLoading || memberBusyId !== null"
  >
    <header class="members-head">
      <div>
        <h2 id="course-members-title">课程成员</h2>
        <p>按账号授予学生或助教权限，也可以调整已有成员的角色。</p>
      </div>
      <p v-if="activeCourseId" class="course-ref">
        课程 <code>{{ activeCourseId }}</code>
      </p>
    </header>

    <form v-if="!hasFixedCourse" class="course-form" @submit.prevent="loadCourse">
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
      <button class="button-secondary" type="submit" :disabled="loading || !courseIdInput.trim()">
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

          <div class="table-wrap" tabindex="0" role="region" aria-label="课程成员表格，可横向滚动">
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
                <tr v-for="member in members" :key="member.userId">
                  <td class="username">{{ member.username }}</td>
                  <td>
                    <span class="role-badge" :class="`role-${member.role}`">{{ roleLabel(member.role) }}</span>
                  </td>
                  <td><time :datetime="member.createdAt">{{ formatDate(member.createdAt) }}</time></td>
                  <td class="actions">
                    <span v-if="member.role === 'teacher'" class="protected">教师角色不可修改或撤销</span>
                    <template v-else-if="confirmingRevokeId === member.userId">
                      <span class="confirm-copy">确认撤销？</span>
                      <button
                        class="button-quiet danger"
                        type="button"
                        :disabled="memberBusyId !== null"
                        @click="revokeMember(member)"
                      >
                        {{ memberBusyId === member.userId ? '正在撤销…' : '确认撤销' }}
                      </button>
                      <button
                        class="button-quiet"
                        type="button"
                        :disabled="memberBusyId !== null"
                        @click="confirmingRevokeId = null"
                      >
                        取消
                      </button>
                    </template>
                    <template v-else>
                      <button
                        class="button-quiet"
                        type="button"
                        :disabled="memberBusyId !== null"
                        @click="changeRole(member, alternateRole(member.role))"
                      >
                        {{ memberBusyId === member.userId ? '处理中…' : alternateRoleLabel(member.role) }}
                      </button>
                      <button
                        class="button-quiet danger"
                        type="button"
                        :disabled="memberBusyId !== null"
                        @click="confirmingRevokeId = member.userId"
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

        <p v-if="actionError" class="error" role="alert">{{ actionError }}</p>
        <p v-if="notice" class="notice" role="status">{{ notice }}</p>

        <section class="grant-panel" aria-labelledby="grant-title">
          <div class="grant-head">
            <h3 id="grant-title">添加或更新成员</h3>
            <p>输入完整账号名。可以直接授予，也可以先查询账号确认身份。</p>
          </div>

          <form class="grant-form" @submit.prevent="submitGrant">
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
                class="button-secondary"
                type="button"
                :disabled="lookupLoading || grantLoading || !accountName.trim()"
                @click="lookupAccount"
              >
                {{ lookupLoading ? '正在查询…' : '查询账号' }}
              </button>
              <button
                class="button-primary"
                type="submit"
                :disabled="grantLoading || lookupLoading || !accountName.trim()"
              >
                {{ grantLoading ? '正在授予…' : '授予权限' }}
              </button>
            </div>
          </form>

          <p v-if="lookupError" class="error" role="alert">{{ lookupError }}</p>
          <div v-if="lookupResult" class="lookup-result" role="status">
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
  border-block-start: 4px solid var(--accent);
  border-inline: 1px solid var(--rule);
  border-block-end: 1px solid var(--rule);
  background: var(--surface);
  padding: clamp(1.35rem, 4vw, 2.5rem);
  margin-block-end: clamp(3rem, 7vw, 6rem);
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
  font-size: clamp(1.5rem, 3vw, 2rem);
  line-height: 1.1;
  letter-spacing: -.03em;
}

.members-head p,
.grant-head p {
  margin: .55rem 0 0;
  max-width: 62ch;
  color: var(--muted);
  font-size: .9rem;
  line-height: 1.6;
}

.course-ref {
  flex: none;
  margin: 0;
  max-width: 24rem;
  color: var(--muted);
  font-size: .78rem;
  line-height: 1.5;
  overflow-wrap: anywhere;
  text-align: right;
}

code {
  font-family: ui-monospace, 'Cascadia Mono', 'SFMono-Regular', Consolas, monospace;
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
  border-block-end: 1px solid var(--rule);
}

.field {
  display: grid;
  gap: .45rem;
}

label {
  font-size: .82rem;
  font-weight: 700;
}

input,
select {
  width: 100%;
  min-height: 2.875rem;
  font: inherit;
  border: 1px solid #848995;
  border-radius: 0;
  background: #fff;
  color: inherit;
  padding: .65rem .75rem;
}

select {
  appearance: none;
  background-image:
    linear-gradient(45deg, transparent 50%, #191b22 50%),
    linear-gradient(135deg, #191b22 50%, transparent 50%);
  background-position:
    calc(100% - 1rem) 1.2rem,
    calc(100% - .7rem) 1.2rem;
  background-repeat: no-repeat;
  background-size: .3rem .3rem;
  padding-inline-end: 2.2rem;
}

input:disabled,
select:disabled {
  background: #ececee;
  color: var(--muted);
}

.hint {
  margin: 0;
  color: var(--muted);
  font-size: .78rem;
  line-height: 1.5;
}

.button-primary,
.button-secondary,
.button-quiet {
  min-height: 2.5rem;
  border-radius: 0;
  padding: .5rem .85rem;
  font-size: .86rem;
  font-weight: 700;
}

.button-primary {
  border: 1px solid var(--accent);
  background: var(--accent);
  color: #fff;
}

.button-secondary {
  border: 1px solid var(--accent);
  background: transparent;
  color: var(--accent);
}

.button-quiet {
  border: 1px solid var(--rule);
  background: #fff;
  color: var(--accent);
}

.button-quiet.danger {
  color: #191b22;
}

.button-primary:disabled,
.button-secondary:disabled,
.button-quiet:disabled {
  opacity: .55;
}

.state,
.notice,
.error {
  margin: 0 0 1rem;
  font-size: .9rem;
  line-height: 1.55;
}

.state {
  padding: 1rem;
  border: 1px solid var(--rule);
  background: #fff;
  color: var(--muted);
}

.state-compact {
  padding: .7rem .85rem;
  margin-block-end: 1rem;
}

.notice {
  padding: .7rem .85rem;
  border: 1px solid var(--rule);
  border-block-start: 3px solid var(--accent);
  background: #fff;
}

.error {
  padding: .7rem .85rem;
  border: 1px solid #191b22;
  background: #fff;
}

.table-wrap {
  overflow-x: auto;
  margin-block-end: 1.75rem;
  border: 1px solid var(--rule);
  background: #fff;
}

table {
  width: 100%;
  min-width: 42rem;
  border-collapse: collapse;
  font-size: .88rem;
}

th,
td {
  padding: .8rem .9rem;
  border-block-end: 1px solid var(--rule);
  text-align: start;
  vertical-align: middle;
}

th {
  background: #fff;
  font-size: .72rem;
  font-weight: 700;
  letter-spacing: .06em;
  text-transform: uppercase;
}

tbody tr:last-child td {
  border-block-end: 0;
}

.username {
  font-weight: 700;
  overflow-wrap: anywhere;
}

.role-badge {
  display: inline-block;
  border: 1px solid var(--rule);
  padding: .18rem .45rem;
  font-size: .74rem;
  font-weight: 700;
  white-space: nowrap;
}

.role-teacher {
  border-color: var(--accent);
  background: var(--accent);
  color: #fff;
}

.role-ta {
  border-color: var(--accent);
  color: var(--accent);
}

.role-student {
  color: var(--muted);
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
  font-size: .78rem;
}

.confirm-copy {
  font-weight: 700;
}

.grant-panel {
  padding-block-start: 1.5rem;
  border-block-start: 1px solid var(--rule);
}

.grant-head h3 {
  margin: 0;
  font-size: 1.05rem;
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
  border: 1px solid var(--rule);
  background: #fff;
  font-size: .84rem;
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

  .members {
    padding: 1.1rem;
  }
}
</style>
