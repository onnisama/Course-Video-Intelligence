import { ApiError } from '../src/api.ts'
import assert from 'node:assert/strict'
import test from 'node:test'

import { courseDate, coursePhoto, newestFirst, recoverCourseAccess, useCourseList, useSelectedCourse } from '../src/courseList.ts'
import { useSessionRecovery } from '../src/sessionRecovery.ts'

const teacherCourses = [{ id: 'teacher-course', title: '教师课程', role: 'teacher' }]
const studentCourses = [{ id: 'student-course', title: '学生课程', role: 'student' }]

test('上一会话的课程响应不能覆盖当前账号的课程', async () => {
  const teacher = Promise.withResolvers()
  const student = Promise.withResolvers()
  const requests = [teacher.promise, student.promise]
  const state = useCourseList(() => requests.shift())

  const previousSession = state.loadCourses()
  state.resetCourses()
  assert.deepEqual(state.courses.value, [])
  assert.equal(state.coursesLoading.value, false)

  const currentSession = state.loadCourses()
  student.resolve(studentCourses)
  await currentSession
  teacher.resolve(teacherCourses)
  await previousSession

  assert.deepEqual(state.courses.value, studentCourses)
  assert.equal(state.coursesError.value, '')
})

test('较早的失败不能修改最新请求的错误和加载状态', async () => {
  const earlier = Promise.withResolvers()
  const latest = Promise.withResolvers()
  const requests = [earlier.promise, latest.promise]
  const state = useCourseList(() => requests.shift())

  const earlierLoad = state.loadCourses()
  const latestLoad = state.loadCourses()
  earlier.reject(new Error('较早的请求失败'))
  await earlierLoad
  assert.equal(state.coursesLoading.value, true)
  assert.equal(state.coursesError.value, '')

  latest.reject(new Error('最新的请求失败'))
  await latestLoad
  assert.equal(state.coursesLoading.value, false)
  assert.match(state.coursesError.value, /暂时无法加载/)
})

test('助教被改为学生后，权限拒绝会重新加载身份并关闭工作区', async () => {
  const taCourse = { id: 'course-1', title: '合成课程', role: 'ta' }
  const studentCourse = { ...taCourse, role: 'student' }
  const responses = [[taCourse], [studentCourse]]
  const state = useCourseList(async () => responses.shift())
  assert.equal(await state.loadCourses(), true)
  let accessLost = 0
  const selected = useSelectedCourse(state.courses, state.loadCourses, () => { accessLost++ })

  selected.openCourse(taCourse)
  assert.equal(selected.selectedCourse.value?.role, 'ta')
  await selected.refreshAfterAccessDenied(taCourse.id)

  assert.equal(accessLost, 1)
  assert.equal(selected.selectedCourseId.value, null)
  assert.equal(selected.selectedCourse.value, undefined)
  assert.deepEqual(state.courses.value, [studentCourse])
})

test('角色刷新失败时保留当前工作区，等待用户重试', async () => {
  const taCourse = { id: 'course-1', title: '合成课程', role: 'ta' }
  let requests = 0
  const state = useCourseList(async () => {
    requests++
    if (requests === 1) return [taCourse]
    throw new Error('fixture: network unavailable')
  })
  assert.equal(await state.loadCourses(), true)
  let accessLost = 0
  const selected = useSelectedCourse(state.courses, state.loadCourses, () => { accessLost++ })
  selected.openCourse(taCourse)

  await selected.refreshAfterAccessDenied(taCourse.id)

  assert.equal(accessLost, 0)
  assert.equal(selected.selectedCourseId.value, taCourse.id)
  assert.equal(selected.selectedCourse.value?.role, 'ta')
  assert.match(state.coursesError.value, /暂时无法加载课程列表/)
})

test('角色变为教师时保留当前工作区并更新可执行操作', async () => {
  const taCourse = { id: 'course-1', title: '合成课程', role: 'ta' }
  const teacherCourse = { ...taCourse, role: 'teacher' }
  const responses = [[taCourse], [teacherCourse]]
  const state = useCourseList(async () => responses.shift())
  assert.equal(await state.loadCourses(), true)
  let accessLost = 0
  const selected = useSelectedCourse(state.courses, state.loadCourses, () => { accessLost++ })
  selected.openCourse(taCourse)

  await selected.refreshAfterAccessDenied(taCourse.id)

  assert.equal(accessLost, 0)
  assert.equal(selected.selectedCourseId.value, taCourse.id)
  assert.equal(selected.selectedCourse.value?.role, 'teacher')
})

test('权限被拒后同一账号继续刷新角色', async () => {
  const calls = []
  const result = await recoverCourseAccess({
    courseId: 'course-1',
    currentUserId: 'ta-1',
    isCurrentSession: () => true,
    readCurrentUser: async () => ({ id: 'ta-1', username: 'assistant1' }),
    refreshRole: async (courseId) => {
      calls.push(`refresh:${courseId}`)
    },
    switchIdentity: async () => {
      calls.push('switch')
    },
    sessionExpired: async () => {
      calls.push('expired')
    },
  })

  assert.equal(result, 'same-user')
  assert.deepEqual(calls, ['refresh:course-1'])
})

test('权限被拒后发现会话已失效时返回登录页', async () => {
  let expired = 0
  const result = await recoverCourseAccess({
    courseId: 'course-1',
    currentUserId: 'ta-1',
    isCurrentSession: () => true,
    readCurrentUser: async () => null,
    refreshRole: async () => {
      throw new Error('不应刷新旧身份角色')
    },
    switchIdentity: async () => {
      throw new Error('不应切换身份')
    },
    sessionExpired: async () => {
      expired++
    },
  })

  assert.equal(result, 'expired')
  assert.equal(expired, 1)
})

test('权限被拒后无法核对会话时不更新课程', async () => {
  let calls = 0
  const result = await recoverCourseAccess({
    courseId: 'course-1',
    currentUserId: 'ta-1',
    isCurrentSession: () => true,
    readCurrentUser: async () => {
      throw new Error('fixture: auth unavailable')
    },
    refreshRole: async () => {
      calls++
    },
    switchIdentity: async () => {
      calls++
    },
    sessionExpired: async () => {
      calls++
    },
  })

  assert.equal(result, 'unavailable')
  assert.equal(calls, 0)
})

test('跨标签页换号后先清空旧课程，再加载新账号列表', async () => {
  const taCourse = { id: 'course-a', title: '助教课程', role: 'ta' }
  const studentCourse = { id: 'course-b', title: '学生课程', role: 'student' }
  const responses = [[taCourse], [studentCourse]]
  const state = useCourseList(async () => responses.shift())
  assert.equal(await state.loadCourses(), true)
  let accessLost = 0
  const selected = useSelectedCourse(state.courses, state.loadCourses, () => { accessLost++ })
  selected.openCourse(taCourse)
  let switched = 0

  const result = await recoverCourseAccess({
    courseId: taCourse.id,
    currentUserId: 'ta-1',
    isCurrentSession: () => true,
    readCurrentUser: async () => ({ id: 'student-1', username: 'student1' }),
    refreshRole: async () => {
      throw new Error('换号后不应走同账号刷新')
    },
    switchIdentity: async () => {
      switched++
      selected.closeCourse()
      state.resetCourses()
      assert.deepEqual(state.courses.value, [])
      assert.equal(selected.selectedCourse.value, undefined)
      await state.loadCourses()
    },
    sessionExpired: async () => {
      throw new Error('换号后不应按会话失效处理')
    },
  })

  assert.equal(result, 'switched')
  assert.equal(switched, 1)
  assert.equal(accessLost, 0)
  assert.deepEqual(state.courses.value, [studentCourse])
  assert.equal(selected.selectedCourseId.value, null)
  assert.equal(selected.selectedCourse.value, undefined)
})

test('跨标签页换号后新账号课程列表失败时不残留旧账号数据', async () => {
  const oldCourse = { id: 'course-a', title: '旧账号课程', role: 'teacher' }
  let requests = 0
  const state = useCourseList(async () => {
    requests++
    if (requests === 1) return [oldCourse]
    throw new Error('fixture: new account courses unavailable')
  })
  assert.equal(await state.loadCourses(), true)
  const selected = useSelectedCourse(state.courses, state.loadCourses)
  selected.openCourse(oldCourse)

  const result = await recoverCourseAccess({
    courseId: oldCourse.id,
    currentUserId: 'teacher-1',
    isCurrentSession: () => true,
    readCurrentUser: async () => ({ id: 'student-1', username: 'student1' }),
    refreshRole: async () => {
      throw new Error('换号后不应走同账号刷新')
    },
    switchIdentity: async () => {
      selected.closeCourse()
      state.resetCourses()
      await state.loadCourses()
    },
    sessionExpired: async () => {
      throw new Error('换号后不应按会话失效处理')
    },
  })

  assert.equal(result, 'switched')
  assert.deepEqual(state.courses.value, [])
  assert.match(state.coursesError.value, /暂时无法加载课程列表/)
  assert.equal(selected.selectedCourseId.value, null)
  assert.equal(selected.selectedCourse.value, undefined)
})

test('身份核对期间已退出登录时忽略迟到的会话失效结果', async () => {
  let version = 1
  let expired = 0
  const pending = Promise.withResolvers()
  const resultPromise = recoverCourseAccess({
    courseId: 'course-1',
    currentUserId: 'ta-1',
    isCurrentSession: () => version === 1,
    readCurrentUser: async () => pending.promise,
    refreshRole: async () => {
      throw new Error('不应刷新角色')
    },
    switchIdentity: async () => {
      throw new Error('不应切换身份')
    },
    sessionExpired: async () => {
      expired++
    },
  })

  version = 2
  pending.resolve(null)
  assert.equal(await resultPromise, 'stale')
  assert.equal(expired, 0)
})

test('身份核对期间重新登录后忽略迟到的旧账号身份', async () => {
  let version = 1
  let switched = 0
  const pending = Promise.withResolvers()
  const resultPromise = recoverCourseAccess({
    courseId: 'course-1',
    currentUserId: 'ta-1',
    isCurrentSession: () => version === 1,
    readCurrentUser: async () => pending.promise,
    refreshRole: async () => {
      throw new Error('不应刷新角色')
    },
    switchIdentity: async () => {
      switched++
    },
    sessionExpired: async () => {
      throw new Error('不应按会话失效处理')
    },
  })

  version = 3
  pending.resolve({ id: 'student-1', username: 'student1' })
  assert.equal(await resultPromise, 'stale')
  assert.equal(switched, 0)
})

test('身份核对期间会话变化时忽略迟到的会话核对错误', async () => {
  let version = 1
  const pending = Promise.withResolvers()
  const resultPromise = recoverCourseAccess({
    courseId: 'course-1',
    currentUserId: 'ta-1',
    isCurrentSession: () => version === 1,
    readCurrentUser: async () => pending.promise,
    refreshRole: async () => {
      throw new Error('不应刷新角色')
    },
    switchIdentity: async () => {
      throw new Error('不应切换身份')
    },
    sessionExpired: async () => {
      throw new Error('不应按会话失效处理')
    },
  })

  version = 2
  pending.reject(new Error('fixture: stale auth error'))
  assert.equal(await resultPromise, 'stale')
})

test('收到另一标签页的变更事件之前，拒绝已经返回的旧身份和课程', async () => {
  let revision = 'student-session'
  const student = { id: 'student-1', username: 'student1' }
  const teacher = { id: 'teacher-1', username: 'teacher1' }
  const me = Promise.withResolvers()
  const oldCourses = Promise.withResolvers()
  const session = useSessionRecovery({
    currentUser: async () => teacher,
    checkHealth: async () => {},
    readRevision: () => revision,
  })
  session.signIn(student)
  const version = session.sessionVersion()
  const invalid = () => assert.fail('会话已变化，不应执行旧身份核对的后续操作')
  const pendingAccess = recoverCourseAccess({
    courseId: 'course-1',
    currentUserId: student.id,
    isCurrentSession: () => session.isCurrentSession(version),
    readCurrentUser: () => me.promise,
    refreshRole: invalid,
    switchIdentity: invalid,
    sessionExpired: invalid,
  })
  let requests = 0
  const courseList = useCourseList(() => {
    requests++
    return oldCourses.promise
  }, session.isCurrentSession)
  const pendingCourses = courseList.loadCourses()

  revision = 'teacher-session'
  me.resolve(student)
  oldCourses.resolve([{ id: 'course-1', title: '旧会话课程', role: 'student' }])
  assert.equal(await pendingAccess, 'stale')
  assert.equal(await pendingCourses, false)
  assert.deepEqual(courseList.courses.value, [])
  assert.equal(await courseList.loadCourses(), false)
  assert.equal(requests, 1)
})

test('新建课程排到首位且不改动原列表，缺失时不补造课程', () => {
  const items = [...studentCourses, ...teacherCourses]
  assert.deepEqual(newestFirst(items, 'teacher-course'), [...teacherCourses, ...studentCourses])
  assert.equal(items[0].role, 'student')
  assert.equal(newestFirst(items, 'unknown'), items)
  assert.equal(newestFirst(items, null), items)
})

test('课程日期仅显示有效元数据', () => {
  assert.equal(courseDate(''), '')
  assert.equal(courseDate('invalid'), '')
  assert.match(courseDate('2026-09-03T12:00:00'), /2026.*9.*3/)
})

test('课程封面按课程主题选择，陌生课名稳定使用通用学习场景', () => {
  const photos = ['软件工程', '操作系统', '智能计算系统'].map(coursePhoto)
  assert.equal(new Set(photos).size, 3)
  assert.equal(coursePhoto('软件工程'), coursePhoto('程序设计'))
  assert.ok([4145190, 256541, 207662].includes(coursePhoto('古典文学')))
})

test('当前会话刷新课程列表收到 401 时清空已有课程，不显示普通加载错误', async () => {
  let expired = false
  const state = useCourseList(async () => {
    if (expired) throw new ApiError(401, 'AUTH_REQUIRED')
    return teacherCourses
  }, () => true, failure => {
    assert.equal(failure.status, 401)
    state.resetCourses()
    return true
  })
  await state.loadCourses()
  assert.equal(state.courses.value.length, 1)
  expired = true
  assert.equal(await state.loadCourses(), false)
  assert.deepEqual(state.courses.value, [])
  assert.equal(state.coursesLoading.value, false)
  assert.equal(state.coursesError.value, '')
})

test('旧请求及其他标签页切换身份前发出的请求返回 401 时不能登出新会话', async () => {
  const old = Promise.withResolvers()
  const stale = Promise.withResolvers()
  const requests = [old.promise, Promise.resolve(studentCourses), stale.promise]
  let current = true
  let calls = 0
  const state = useCourseList(() => requests.shift(), () => current, () => { calls++; return true })
  const first = state.loadCourses()
  await state.loadCourses()
  old.reject(new ApiError(401))
  await first
  const last = state.loadCourses()
  current = false
  stale.reject(new ApiError(401))
  await last
  assert.equal(calls, 0)
  assert.deepEqual(state.courses.value, studentCourses)
})
