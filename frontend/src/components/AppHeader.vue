<script setup lang="ts">
import type { CourseRole } from '../api'
import { roleLabel } from '../courseList'
import Brand from './Brand.vue'

defineProps<{
  username: string
  role?: CourseRole
  studentPage: boolean
  reviewPage?: boolean
  loggingOut: boolean
  saving: boolean
}>()
const emit = defineEmits<{ back: []; logout: [] }>()
</script>

<template>
  <header class="topbar" :class="{ 'compact-topbar': studentPage || reviewPage, 'review-topbar': reviewPage }">
    <div class="bar-inner">
      <Brand />
      <nav aria-label="主导航">
        <a v-if="studentPage" class="nav-back" href="./">
          <svg class="back-chevron" width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <path d="M12.5 4.5 7 10l5.5 5.5" />
          </svg>
          我的课程
        </a>
        <button v-else-if="role" :disabled="saving" @click="emit('back')">我的课程</button>
        <span v-else aria-current="page">我的课程</span>
        <span v-if="studentPage || role" :aria-current="reviewPage ? undefined : 'page'" class="path">
          {{ studentPage ? '课程视频' : role === 'teacher' ? '管理课程' : '查看视频' }}
        </span>
        <span v-if="reviewPage" aria-current="page" class="path review-path">视频审核</span>
      </nav>
      <div class="identity" aria-label="当前账号">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <circle cx="12" cy="7" r="4"/><path d="M4 21v-2a8 6 0 0 1 16 0v2"/>
        </svg>
        <span tabindex="0" :data-name="username">{{ username }}</span>
        <strong v-if="role">{{ roleLabel(role) }}</strong>
      </div>
      <button class="logout" :disabled="loggingOut || (reviewPage && saving)" @click="emit('logout')">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
          <path d="M10 4H4v16h6M9 12h12m-5-5 5 5-5 5"/>
        </svg>
        {{ loggingOut ? '正在退出…' : '退出登录' }}
      </button>
    </div>
  </header>
</template>

<style scoped>
.topbar { background: var(--paper); border-bottom: var(--border); }
.bar-inner { width: 100%; padding-inline: clamp(var(--s4), 2vw, var(--s6)); margin: auto; }
.nav-back { display: inline-flex; align-items: center; gap: var(--s1); }
.back-chevron { display: none; }
.bar-inner, .bar-inner nav, .logout, .identity {
  display: flex;
  align-items: center;
  gap: var(--s2);
  font-size: var(--text-sm);
}
.bar-inner { min-height: calc(var(--nav-height) - 1px); gap: var(--s6); }
.bar-inner nav { border-left: var(--border); padding-left: var(--s6); }
.bar-inner nav a, .bar-inner nav button, .logout { color: var(--muted); text-decoration: none; }
.bar-inner nav a:hover, .bar-inner nav button:hover, .logout:hover { color: var(--accent); }
.bar-inner [aria-current] { font-weight: 600; }
.path::before { content: '/'; margin-right: var(--s2); color: var(--control-line); }
.identity {
  position: relative;
  margin-left: auto;
  background: var(--surface);
  border-radius: var(--pill);
  padding: var(--s1) var(--s3);
  min-width: 0;
}
.identity span { min-width: 0; max-width: 22vw; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.identity span:is(:hover, :focus-visible)::after {
  content: attr(data-name);
  position: absolute;
  top: 100%;
  right: 0;
  width: max-content;
  max-width: min(50vw, 24rem);
  white-space: normal;
  overflow-wrap: anywhere;
  background: var(--paper);
  padding: var(--s2);
  border: var(--border);
  border-radius: var(--radius);
  box-shadow: var(--shadow);
  z-index: 1;
}
.identity strong { flex: none; white-space: nowrap; font-size: var(--text-xs); color: var(--accent); }
@media (max-width: 900px) {
  .bar-inner { gap: var(--s3); }
  .bar-inner nav { padding-left: var(--s3); }
}
@media (max-width: 700px) {
  .bar-inner { flex-wrap: wrap; gap: var(--s3); padding-block: var(--s3); }
  .bar-inner nav { order: 1; width: 100%; border: none; padding: 0; }
  .bar-inner .brand { font-size: var(--text-lg); }
  .logout svg, .identity svg { display: none; }
  .identity { padding-inline: var(--s2); }
  .compact-topbar .bar-inner {
    width: 100%;
    min-height: 48px;
    flex-wrap: nowrap;
    gap: var(--s2);
    padding: var(--s2) var(--s3);
  }
  .compact-topbar .brand { display: none; }
  .compact-topbar .bar-inner nav { order: 0; width: auto; flex: none; }
  .compact-topbar .nav-back { color: var(--ink); font-weight: 600; }
  .compact-topbar .back-chevron { display: inline-block; }
  .compact-topbar .path { display: none; }
  .review-topbar .review-path { display: inline; }
  .review-topbar .identity span { max-width: 15vw; }
  .compact-topbar:not(.review-topbar) .identity span { max-width: 28vw; }
  .compact-topbar .logout { flex: none; white-space: nowrap; }
}
@media (max-width: 360px) {
  .review-topbar .identity span { display: none; }
}
</style>
