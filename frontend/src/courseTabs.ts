import { ref } from 'vue'

export const courseTabs = [
  { id: 'videos', label: '视频' },
  { id: 'feedback', label: '反馈' },
  { id: 'members', label: '成员' },
  { id: 'settings', label: '设置' },
] as const
export type CourseTab = typeof courseTabs[number]['id']

export const taCourseTabs = [
  { id: 'videos', label: '视频' },
  { id: 'feedback', label: '反馈' },
] as const

export function tabsForRole(teacher: boolean) {
  return teacher ? courseTabs : taCourseTabs
}

// 每次进入课程创建一份。切换页签只改变可见区域，不丢弃文件选择、反馈筛选和成员表单。
export function useCourseTabs(teacher = true) {
  const tabs = tabsForRole(teacher)
  const active = ref<CourseTab>('videos')
  const feedbackVisited = ref(false)
  const membersVisited = ref(false)
  const uploadOpen = ref(false)

  function select(tab: CourseTab) {
    if (!tabs.some((item) => item.id === tab)) return
    active.value = tab
    if (tab === 'feedback') feedbackVisited.value = true
    if (tab === 'members') membersVisited.value = true
  }

  function navigate(key: string) {
    const index = tabs.findIndex(tab => tab.id === active.value)
    const last = tabs.length - 1
    switch (key) {
      case 'Home': select(tabs[0].id); break
      case 'End': select(tabs[last].id); break
      case 'ArrowLeft': select(tabs[index === 0 ? last : index - 1].id); break
      case 'ArrowRight': select(tabs[index === last ? 0 : index + 1].id); break
      default: return false
    }
    return true
  }

  function toggleUpload() {
    uploadOpen.value = active.value !== 'videos' || !uploadOpen.value
    select('videos')
  }

  return { tabs, active, feedbackVisited, membersVisited, uploadOpen, select, navigate, toggleUpload }
}
