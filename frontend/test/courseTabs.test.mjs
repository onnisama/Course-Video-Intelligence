import assert from 'node:assert/strict'
import test from 'node:test'
import { useCourseTabs } from '../src/courseTabs.ts'

test('教师课程默认展示视频，首次进入反馈或成员页后保留该页，换课重新初始化', () => {
  const tabs = useCourseTabs()
  assert.equal(tabs.active.value, 'videos')
  assert.equal(tabs.feedbackVisited.value, false)
  assert.equal(tabs.membersVisited.value, false)
  tabs.select('settings')
  assert.equal(tabs.feedbackVisited.value, false)
  assert.equal(tabs.membersVisited.value, false)
  tabs.select('feedback')
  assert.equal(tabs.feedbackVisited.value, true)
  tabs.select('members')
  tabs.select('videos')
  assert.equal(tabs.feedbackVisited.value, true)
  assert.equal(tabs.membersVisited.value, true)
  tabs.toggleUpload()
  tabs.select('members')
  const next = useCourseTabs()
  assert.equal(next.active.value, 'videos')
  assert.equal(next.feedbackVisited.value, false)
  assert.equal(next.membersVisited.value, false)
  assert.equal(next.uploadOpen.value, false)
})

test('助教课程仅暴露视频与反馈页签，忽略教师专属页签并循环导航', () => {
  const tabs = useCourseTabs(false)
  assert.deepEqual(tabs.tabs.map((tab) => tab.id), ['videos', 'feedback'])
  assert.equal(tabs.active.value, 'videos')
  tabs.select('members')
  tabs.select('settings')
  assert.equal(tabs.active.value, 'videos')
  assert.equal(tabs.membersVisited.value, false)

  for (const [key, id] of [
    ['ArrowRight', 'feedback'],
    ['ArrowRight', 'videos'],
    ['ArrowLeft', 'feedback'],
    ['Home', 'videos'],
    ['End', 'feedback'],
  ]) {
    assert.equal(tabs.navigate(key), true)
    assert.equal(tabs.active.value, id)
  }
  assert.equal(tabs.feedbackVisited.value, true)
  assert.equal(tabs.navigate('Tab'), false)
})

test('跨页签保留上传表单，从其他页签点上传会回到视频并展开，即使此前已经展开', () => {
  const tabs = useCourseTabs()
  tabs.toggleUpload()
  tabs.select('members')
  tabs.select('settings')
  assert.equal(tabs.uploadOpen.value, true)
  tabs.toggleUpload()
  assert.equal(tabs.active.value, 'videos')
  assert.equal(tabs.uploadOpen.value, true)
  tabs.toggleUpload()
  assert.equal(tabs.uploadOpen.value, false)
  tabs.select('members')
  tabs.toggleUpload()
  assert.equal(tabs.active.value, 'videos')
  assert.equal(tabs.uploadOpen.value, true)
})

test('方向键循环切换页签，Home 和 End 跳至两端，不拦截 Tab 等其他按键', () => {
  const tabs = useCourseTabs()
  for (const [key, id] of [
    ['ArrowLeft', 'settings'], ['ArrowRight', 'videos'], ['ArrowRight', 'feedback'],
    ['ArrowRight', 'members'], ['End', 'settings'], ['Home', 'videos'],
  ]) {
    assert.equal(tabs.navigate(key), true)
    assert.equal(tabs.active.value, id)
  }
  assert.equal(tabs.navigate('Tab'), false)
  assert.equal(tabs.active.value, 'videos')
})
