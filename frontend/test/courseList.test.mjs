import assert from 'node:assert/strict'
import test from 'node:test'

import { useCourseList, useSelectedCourse } from '../src/courseList.ts'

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
