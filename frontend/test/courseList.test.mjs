import { ApiError } from '../src/api.ts'
import assert from 'node:assert/strict'
import test from 'node:test'

import { courseDate, coursePhoto, newestFirst, recoverCourseAccess, useCourseList, useCourseTitleDraft, useSelectedCourse } from '../src/courseList.ts'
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

test('建课成功后列表刷新 503 时保留本地新课并提供可恢复的重试状态', async () => {
  const existing = {
    id: 'course-1',
    title: '软件工程基础',
    role: 'teacher',
    createdAt: '2026-09-01T08:00:00Z',
    updatedAt: '2026-09-01T08:00:00Z',
  }
  const created = {
    id: 'course-2',
    title: '计算机网络',
    createdAt: '2026-09-02T09:00:00Z',
    updatedAt: '2026-09-02T09:00:00Z',
  }
  let calls = 0
  const state = useCourseList(async () => {
    calls++
    if (calls === 1) return [existing]
    if (calls === 2 || calls === 3) throw new ApiError(503, 'COURSE_UNAVAILABLE')
    if (calls === 4) return [existing, { ...created, role: 'teacher' }]
    throw new ApiError(503, 'COURSE_UNAVAILABLE')
  })

  assert.equal(await state.loadCourses(), true)
  state.upsertCreatedCourse(created)
  assert.deepEqual(state.courses.value.map(item => item.id), ['course-2', 'course-1'])
  assert.equal(state.courses.value[0].role, 'teacher')

  assert.equal(await state.refreshCourses({ reason: 'create', courseId: created.id }), false)
  assert.equal(state.coursesLoading.value, false)
  assert.equal(state.coursesRefreshing.value, false)
  assert.equal(state.coursesError.value, '')
  assert.match(state.coursesRefreshError.value, /课程已创建.*暂时无法同步/)
  assert.deepEqual(state.courses.value.map(item => item.id), ['course-2', 'course-1'])

  // 再次手动重试仍返回 503 时保留建课未同步上下文且不丢本地新课
  assert.equal(await state.refreshCourses(), false)
  assert.match(state.coursesRefreshError.value, /课程已创建.*暂时无法同步/)
  assert.equal(state.courses.value.length, 2)

  // 重试恢复成功后清空错误与建课未同步标记
  assert.equal(await state.refreshCourses(), true)
  assert.equal(state.coursesRefreshError.value, '')
  assert.deepEqual(state.courses.value.map(item => item.id), ['course-1', 'course-2'])

  // 后续无关刷新失败不再误提示“课程已创建”
  assert.equal(await state.refreshCourses(), false)
  assert.doesNotMatch(state.coursesRefreshError.value, /课程已创建/)
  assert.match(state.coursesRefreshError.value, /暂时无法加载课程列表/)
})

test('改名成功后列表刷新 503 时同步本地标题与选中课程标题，并支持重试恢复', async () => {
  const initial = {
    id: 'course-1',
    title: '旧课程名',
    role: 'teacher',
    createdAt: '2026-09-01T08:00:00Z',
    updatedAt: '2026-09-01T08:00:00Z',
  }
  const renamed = {
    id: 'course-1',
    title: '新课程名',
    createdAt: '2026-09-01T08:00:00Z',
    updatedAt: '2026-09-03T10:00:00Z',
  }
  let calls = 0
  const state = useCourseList(async () => {
    calls++
    if (calls === 1) return [initial]
    if (calls === 2) throw new ApiError(503, 'COURSE_UNAVAILABLE')
    return [{ ...renamed, role: 'teacher' }]
  })

  assert.equal(await state.loadCourses(), true)
  const selected = useSelectedCourse(state.courses, state.loadCourses)
  selected.openCourse(initial)

  state.applyRenamedCourse(renamed)
  assert.equal(selected.selectedCourse.value?.title, '新课程名')
  assert.equal(selected.selectedCourse.value?.role, 'teacher')
  assert.equal(state.courses.value[0].createdAt, initial.createdAt)
  assert.equal(state.courses.value[0].updatedAt, renamed.updatedAt)

  assert.equal(await state.refreshCourses({ reason: 'rename', courseId: renamed.id }), false)
  assert.equal(selected.selectedCourse.value?.title, '新课程名')
  assert.equal(state.coursesError.value, '')
  assert.match(state.coursesRefreshError.value, /课程名称已保存.*暂时无法同步/)

  assert.equal(await state.refreshCourses(), true)
  assert.equal(state.coursesRefreshError.value, '')
  assert.equal(selected.selectedCourse.value?.title, '新课程名')
})

test('早于建课或改名发出的慢速列表响应晚到时不能覆写本地新状态，也不卡死加载态', async () => {
  const staleLoad = Promise.withResolvers()
  const staleRefresh = Promise.withResolvers()
  const responses = [staleLoad.promise, staleRefresh.promise]
  const state = useCourseList(() => responses.shift())

  const pendingLoad = state.loadCourses()
  assert.equal(state.coursesLoading.value, true)

  const created = {
    id: 'course-new',
    title: '新创建课程',
    createdAt: '2026-09-02T09:00:00Z',
    updatedAt: '2026-09-02T09:00:00Z',
  }
  state.upsertCreatedCourse(created)
  assert.equal(state.coursesLoading.value, false)

  staleLoad.resolve([{ id: 'course-old', title: '旧课程', role: 'teacher', createdAt: '', updatedAt: '' }])
  assert.equal(await pendingLoad, false)
  assert.deepEqual(state.courses.value.map(item => item.id), ['course-new'])

  const pendingRefresh = state.refreshCourses()
  assert.equal(state.coursesRefreshing.value, true)

  state.applyRenamedCourse({ ...created, title: '改名后课程', updatedAt: '2026-09-03T10:00:00Z' })
  assert.equal(state.coursesRefreshing.value, false)

  staleRefresh.resolve([{ ...created, title: '旧标题', role: 'teacher' }])
  assert.equal(await pendingRefresh, false)
  assert.equal(state.courses.value[0].title, '改名后课程')
})

test('首次加载失败后建课成功且紧接刷新 503 时仍展示本地新课，重试成功后补齐完整列表', async () => {
  const created = {
    id: 'course-2',
    title: '新课',
    createdAt: '2026-09-02T09:00:00Z',
    updatedAt: '2026-09-02T09:00:00Z',
  }
  const serverAll = [
    { id: 'course-1', title: '历史课程', role: 'student', createdAt: '', updatedAt: '' },
    { ...created, role: 'teacher' },
  ]
  let calls = 0
  const state = useCourseList(async () => {
    calls++
    if (calls <= 2) throw new ApiError(503, 'COURSE_UNAVAILABLE')
    return serverAll
  })

  assert.equal(await state.loadCourses(), false)
  assert.equal(state.hasLoaded.value, false)
  assert.match(state.coursesError.value, /暂时无法加载/)

  state.upsertCreatedCourse(created)
  assert.equal(await state.refreshCourses({ reason: 'create', courseId: created.id }), false)
  assert.equal(state.coursesError.value, '')
  assert.match(state.coursesRefreshError.value, /课程已创建/)
  assert.deepEqual(state.courses.value.map(item => item.id), ['course-2'])

  assert.equal(await state.refreshCourses(), true)
  assert.equal(state.hasLoaded.value, true)
  assert.equal(state.coursesRefreshError.value, '')
  assert.deepEqual(state.courses.value.map(item => item.id), ['course-1', 'course-2'])
})

test('写后刷新收到 401 时交由会话处理清空本地课程，不保留受限数据', async () => {
  let expiredCalls = 0
  const state = useCourseList(
    async () => { throw new ApiError(401, 'AUTH_REQUIRED') },
    () => true,
    failure => {
      if (failure instanceof ApiError && failure.status === 401) {
        expiredCalls++
        state.resetCourses()
        return true
      }
      return false
    },
  )

  state.upsertCreatedCourse({
    id: 'course-1',
    title: '刚建的课',
    createdAt: '2026-09-01T00:00:00Z',
    updatedAt: '2026-09-01T00:00:00Z',
  })
  assert.equal(await state.refreshCourses({ reason: 'create', courseId: 'course-1' }), false)
  assert.equal(expiredCalls, 1)
  assert.deepEqual(state.courses.value, [])
  assert.equal(state.coursesRefreshError.value, '')
  assert.equal(state.coursesError.value, '')
})

test('会话重置后迟到的写后刷新成功或失败均不影响新会话', async () => {
  const first = Promise.withResolvers()
  const second = Promise.withResolvers()
  const requests = [first.promise, second.promise]
  const state = useCourseList(() => requests.shift())

  const staleOk = state.refreshCourses({ reason: 'create', courseId: 'course-1' })
  state.resetCourses()
  const staleFail = state.refreshCourses({ reason: 'rename', courseId: 'course-1' })
  state.resetCourses()

  first.resolve(teacherCourses)
  second.reject(new ApiError(503, 'COURSE_UNAVAILABLE'))
  assert.equal(await staleOk, false)
  assert.equal(await staleFail, false)
  assert.deepEqual(state.courses.value, [])
  assert.equal(state.coursesRefreshError.value, '')
  assert.equal(state.coursesError.value, '')
})

test('点击重试刷新进行中保持错误提示可见以便展示禁用中的正在刷新状态，成功后再清空', async () => {
  const existing = {
    id: 'course-1',
    title: '软件工程基础',
    role: 'teacher',
    createdAt: '2026-09-01T08:00:00Z',
    updatedAt: '2026-09-01T08:00:00Z',
  }
  const renamed = {
    id: 'course-1',
    title: '软件工程进阶',
    createdAt: '2026-09-01T08:00:00Z',
    updatedAt: '2026-09-02T08:00:00Z',
  }
  const retryPending = Promise.withResolvers()
  let calls = 0
  const state = useCourseList(async () => {
    calls++
    if (calls === 1) return [existing]
    if (calls === 2) throw new ApiError(503, 'COURSE_UNAVAILABLE')
    return retryPending.promise
  })

  assert.equal(await state.loadCourses(), true)
  state.applyRenamedCourse(renamed)
  assert.equal(await state.refreshCourses({ reason: 'rename', courseId: renamed.id }), false)
  assert.match(state.coursesRefreshError.value, /课程名称已保存/)

  const retrying = state.refreshCourses()
  assert.equal(state.coursesRefreshing.value, true)
  assert.match(state.coursesRefreshError.value, /课程名称已保存/)

  retryPending.resolve([{ ...renamed, role: 'teacher' }])
  assert.equal(await retrying, true)
  assert.equal(state.coursesRefreshing.value, false)
  assert.equal(state.coursesRefreshError.value, '')
  assert.equal(state.coursesError.value, '')
})

test('刷新重试后远端课程名已更新且无未保存编辑时，输入框自动同步最新标题', async () => {
  const initial = {
    id: 'course-1',
    title: '软件工程（三）',
    role: 'teacher',
    createdAt: '2026-09-01T08:00:00Z',
    updatedAt: '2026-09-01T08:00:00Z',
  }
  const remoteUpdated = {
    ...initial,
    title: '软件工程（终版）',
    updatedAt: '2026-09-04T08:00:00Z',
  }
  let calls = 0
  const state = useCourseList(async () => {
    calls++
    if (calls === 1) return [initial]
    if (calls === 2) throw new ApiError(503, 'COURSE_UNAVAILABLE')
    return [remoteUpdated]
  })

  assert.equal(await state.loadCourses(), true)
  const selected = useSelectedCourse(state.courses, state.loadCourses)
  const draft = useCourseTitleDraft(selected.selectedCourse)
  selected.openCourse(initial)
  assert.equal(draft.editingTitle.value, '软件工程（三）')

  assert.equal(await state.refreshCourses({ reason: 'rename', courseId: initial.id }), false)
  assert.equal(await state.refreshCourses(), true)
  assert.equal(selected.selectedCourse.value?.title, '软件工程（终版）')
  assert.equal(draft.editingTitle.value, '软件工程（终版）')
  assert.equal(draft.titleChangedNotice.value, '')
})

test('存在未保存草稿时远端刷新返回新标题，保留草稿并提示变更，支持一键采用最新名称', async () => {
  const initial = {
    id: 'course-1',
    title: '软件工程（三）',
    role: 'teacher',
    createdAt: '2026-09-01T08:00:00Z',
    updatedAt: '2026-09-01T08:00:00Z',
  }
  const remoteUpdated = {
    ...initial,
    title: '软件工程（终版）',
    updatedAt: '2026-09-04T08:00:00Z',
  }
  let calls = 0
  const state = useCourseList(async () => {
    calls++
    if (calls === 1) return [initial]
    return [remoteUpdated]
  })

  assert.equal(await state.loadCourses(), true)
  const selected = useSelectedCourse(state.courses, state.loadCourses)
  const draft = useCourseTitleDraft(selected.selectedCourse)
  selected.openCourse(initial)

  // 模拟用户正在编辑未保存的本地草稿
  draft.editingTitle.value = '软件工程（本地草稿）'
  assert.equal(await state.refreshCourses(), true)
  assert.equal(selected.selectedCourse.value?.title, '软件工程（终版）')
  assert.equal(draft.editingTitle.value, '软件工程（本地草稿）')
  assert.match(draft.titleChangedNotice.value, /软件工程（终版）/)

  // 点击采用最新名称后同步输入框并清空提示
  draft.adoptLatestTitle()
  assert.equal(draft.editingTitle.value, '软件工程（终版）')
  assert.equal(draft.titleChangedNotice.value, '')
})

test('提交带首尾空白的标题保存成功后，先更新基线再同步列表不误报远端变更提示', async () => {
  const initial = {
    id: 'course-1',
    title: '软件工程基础',
    role: 'teacher',
    createdAt: '2026-09-01T08:00:00Z',
    updatedAt: '2026-09-01T08:00:00Z',
  }
  const state = useCourseList(async () => [initial])
  assert.equal(await state.loadCourses(), true)
  const selected = useSelectedCourse(state.courses, state.loadCourses)
  const draft = useCourseTitleDraft(selected.selectedCourse)
  selected.openCourse(initial)

  draft.editingTitle.value = '  软件工程（三）  '
  const saved = { ...initial, title: '软件工程（三）', updatedAt: '2026-09-03T10:00:00Z' }
  draft.applySavedTitle(initial.id, saved.title)
  state.applyRenamedCourse(saved)

  assert.equal(draft.editingTitle.value, '软件工程（三）')
  assert.equal(draft.syncedTitle.value, '软件工程（三）')
  assert.equal(draft.titleChangedNotice.value, '')
})

test('改名或建课刷新失败提示按课程 ID 隔离，切入其他课程时降级为通用同步失败提示', async () => {
  const teacherCourse = {
    id: 'course-teacher',
    title: '教师课程',
    role: 'teacher',
    createdAt: '2026-09-01T08:00:00Z',
    updatedAt: '2026-09-01T08:00:00Z',
  }
  const taCourse = {
    id: 'course-ta',
    title: '助教课程',
    role: 'ta',
    createdAt: '2026-09-01T08:00:00Z',
    updatedAt: '2026-09-01T08:00:00Z',
  }
  let calls = 0
  const state = useCourseList(async () => {
    calls++
    if (calls === 1) return [teacherCourse, taCourse]
    if (calls <= 3) throw new ApiError(503, 'COURSE_UNAVAILABLE')
    return [{ ...teacherCourse, title: '教师课程新版' }, taCourse]
  })

  assert.equal(await state.loadCourses(), true)
  state.applyRenamedCourse({ ...teacherCourse, title: '教师课程新版' })
  assert.equal(await state.refreshCourses({ reason: 'rename', courseId: teacherCourse.id }), false)

  // 原课程页与列表页保留“课程名称已保存”
  assert.match(state.refreshErrorForCourse(teacherCourse.id), /课程名称已保存/)
  assert.match(state.refreshErrorForCourse(null), /课程名称已保存/)
  assert.match(state.coursesRefreshError.value, /课程名称已保存/)

  // 切换到助教课程 B：降级为通用同步失败提示，不误报“课程名称已保存”
  assert.doesNotMatch(state.refreshErrorForCourse(taCourse.id), /课程名称已保存/)
  assert.match(state.refreshErrorForCourse(taCourse.id), /暂时无法同步最新课程列表/)

  // 在助教课程 B 点击重试仍 503，依然保持通用提示；回原课程仍准确提示
  assert.equal(await state.refreshCourses(), false)
  assert.doesNotMatch(state.refreshErrorForCourse(taCourse.id), /课程名称已保存/)
  assert.match(state.refreshErrorForCourse(teacherCourse.id), /课程名称已保存/)

  // 重试 200 恢复后全部清空
  assert.equal(await state.refreshCourses(), true)
  assert.equal(state.refreshErrorForCourse(taCourse.id), '')
  assert.equal(state.refreshErrorForCourse(teacherCourse.id), '')
  assert.equal(state.coursesRefreshError.value, '')
})
