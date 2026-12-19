import assert from 'node:assert/strict'
import test from 'node:test'

import { demoAccounts, useLoginFields } from '../src/demoAccounts.ts'

test('演示填充只使用三种合成身份，不预置密码', () => {
  assert.deepEqual(demoAccounts, [
    { role: 'teacher', username: 'teacher1' },
    { role: 'ta', username: 'assistant1' },
    { role: 'student', username: 'student1' },
  ])
  const fields = useLoginFields()
  assert.equal(fields.username.value, '')
  assert.equal(fields.password.value, '')
})

test('切换演示账号不会沿用上一账号密码，新的登录表单不保留凭据', () => {
  const fields = useLoginFields()
  const input = crypto.randomUUID()
  fields.fillDemo(demoAccounts[0], input)
  assert.equal(fields.username.value, 'teacher1')
  assert.equal(fields.password.value, input)
  assert.equal(useLoginFields().password.value, '')
  fields.fillDemo(demoAccounts[1])
  assert.equal(fields.username.value, 'assistant1')
  assert.equal(fields.password.value, '')
})
