import { ref } from 'vue'

export const courseTabs = [
  { id: 'videos', label: '视频' },
  { id: 'members', label: '成员' },
  { id: 'settings', label: '设置' },
] as const
export type CourseTab = typeof courseTabs[number]['id']

// 每次进入课程创建一份。切换页签只改变可见区域，不丢弃文件选择和成员表单。
export function useCourseTabs() {
  const active = ref<CourseTab>('videos')
  const membersVisited = ref(false)
  const uploadOpen = ref(false)

  function select(tab: CourseTab) {
    active.value = tab
    if (tab === 'members') membersVisited.value = true
  }

  function navigate(key: string) {
    const index = courseTabs.findIndex(tab => tab.id === active.value)
    const last = courseTabs.length - 1
    switch (key) {
      case 'Home': select(courseTabs[0].id); break
      case 'End': select(courseTabs[last].id); break
      case 'ArrowLeft': select(courseTabs[index === 0 ? last : index - 1].id); break
      case 'ArrowRight': select(courseTabs[index === last ? 0 : index + 1].id); break
      default: return false
    }
    return true
  }

  function toggleUpload() {
    uploadOpen.value = active.value !== 'videos' || !uploadOpen.value
    select('videos')
  }

  return { active, membersVisited, uploadOpen, select, navigate, toggleUpload }
}
