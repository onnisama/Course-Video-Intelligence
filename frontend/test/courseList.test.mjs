import assert from 'node:assert/strict'
import test from 'node:test'

import { useCourseList } from '../src/courseList.ts'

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
