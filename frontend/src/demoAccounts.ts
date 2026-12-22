import { ref } from 'vue'
import type { CourseRole } from './api'

// Mirrors the synthetic fixtures in backend/app/seed_course_roles.py.
// Passwords are chosen locally and must never be bundled.
export const demoAccounts = [
  { role: 'teacher', username: 'teacher1' },
  { role: 'ta', username: 'assistant1' },
  { role: 'student', username: 'student1' },
] as const satisfies readonly { role: CourseRole; username: string }[]

export function useLoginFields() {
  const username = ref('')
  const password = ref('')

  function fillDemo(account: typeof demoAccounts[number], localPassword = '') {
    username.value = account.username
    password.value = localPassword
  }

  function clearPassword() {
    password.value = ''
  }

  function clear() {
    username.value = ''
    password.value = ''
  }

  return { username, password, fillDemo, clearPassword, clear }
}
