<script setup lang="ts">
import type { CourseRole } from '../api'
import { roleLabel } from '../courseList'
import Brand from './Brand.vue'

defineProps<{
  username: string
  role?: CourseRole
  courseTitle?: string
  studentPage: boolean
  reviewPage?: boolean
  loggingOut: boolean
  saving: boolean
}>()
const emit = defineEmits<{ back: []; closeReview: []; logout: [] }>()
</script>

<template>
  <header class="topbar" :class="{ 'compact-topbar': studentPage || reviewPage, 'review-topbar': reviewPage }">
    <div class="bar-inner">
      <Brand />
      <nav aria-label="主导航">
        <a v-if="studentPage" class="nav-back" href="./">
          <svg class="back-chevron" width="15" height="15" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <path d="M12.5 4.5 7 10l5.5 5.5" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
          我的课程
        </a>
        <button v-else-if="role" :disabled="saving" @click="emit('back')">我的课程</button>
        <span v-else aria-current="page">我的课程</span>
        <span v-if="studentPage || role" :aria-current="reviewPage ? undefined : 'page'" class="path">
          <button
            v-if="reviewPage && role"
            type="button"
            class="crumb-btn"
            :title="courseTitle"
            :disabled="saving"
            @click="emit('closeReview')"
          >
            {{ courseTitle || (role === 'teacher' ? '管理课程' : '查看视频') }}
          </button>
          <span v-else class="crumb-text" :title="!studentPage ? courseTitle : undefined">
            {{ studentPage ? '课程视频' : (courseTitle || (role === 'teacher' ? '管理课程' : '查看视频')) }}
          </span>
        </span>
        <span v-if="reviewPage" aria-current="page" class="path review-path">视频审核</span>
      </nav>
      <div class="identity" aria-label="当前账号">
        <span class="role-dot" :data-role="role || 'default'" aria-hidden="true"></span>
        <span class="username" tabindex="0" :data-name="username">{{ username }}</span>
        <strong v-if="role" class="role-tag" :data-role="role">{{ roleLabel(role) }}</strong>
      </div>
      <button class="logout" :disabled="loggingOut || (reviewPage && saving)" @click="emit('logout')">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M10 4H5a1 1 0 0 0-1 1v14a1 1 0 0 0 1 1h5M15 17l5-5-5-5M20 12H9" />
        </svg>
        {{ loggingOut ? '正在退出…' : '退出登录' }}
      </button>
    </div>
  </header>
</template>

<style scoped>
.topbar {
  position: sticky;
  top: 0;
  z-index: 30;
  background: rgba(255, 255, 255, 0.86);
  backdrop-filter: blur(12px);
  -webkit-backdrop-filter: blur(12px);
  border-bottom: 1px solid var(--rule);
}
.bar-inner {
  width: 100%;
  padding-inline: clamp(var(--s4), 2vw, var(--s6));
  margin: auto;
  min-height: calc(var(--nav-height) - 1px);
  gap: var(--s5);
}
.nav-back { display: inline-flex; align-items: center; gap: var(--s1); }
.back-chevron { display: none; }
.bar-inner, .bar-inner nav, .logout, .identity {
  display: flex;
  align-items: center;
  gap: var(--s2);
  font-size: var(--text-sm);
}
.bar-inner nav {
  border-left: 1px solid var(--rule-strong);
  padding-left: var(--s5);
  gap: var(--s2);
}
.bar-inner nav a, .bar-inner nav button {
  color: var(--muted);
  text-decoration: none;
  padding: 5px 8px;
  border-radius: var(--radius-sm);
  transition: color var(--dur-fast) var(--ease-out), background-color var(--dur-fast) var(--ease-out);
}
.bar-inner nav a:hover, .bar-inner nav button:hover {
  color: var(--ink);
  background: var(--surface);
}
.bar-inner [aria-current] {
  font-weight: 600;
  color: var(--ink);
}
.path {
  display: inline-flex;
  align-items: center;
  gap: var(--s2);
}
.path::before {
  content: '';
  width: 5px;
  height: 5px;
  border-top: 1.5px solid var(--subtle);
  border-right: 1.5px solid var(--subtle);
  transform: rotate(45deg);
  margin-right: 2px;
  opacity: .7;
}
.crumb-btn, .crumb-text {
  max-width: 24ch;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  display: inline-block;
}
.crumb-btn {
  color: var(--muted);
  font-weight: 500;
}
.crumb-btn:enabled:hover {
  color: var(--accent);
}
.identity {
  position: relative;
  margin-left: auto;
  background: var(--canvas);
  box-shadow: inset 0 0 0 1px var(--rule);
  border-radius: var(--pill);
  padding: 4px 10px 4px 9px;
  min-width: 0;
  gap: 7px;
}
.role-dot {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--subtle);
}
.role-dot[data-role="teacher"] { background: var(--accent); }
.role-dot[data-role="ta"] { background: var(--success); }
.role-dot[data-role="student"] { background: var(--amber); }
.identity .username {
  min-width: 0;
  max-width: 20vw;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  font-weight: 500;
  color: var(--ink);
}
.identity .username:is(:hover, :focus-visible)::after {
  content: attr(data-name);
  position: absolute;
  top: calc(100% + 6px);
  right: 0;
  width: max-content;
  max-width: min(50vw, 24rem);
  white-space: normal;
  overflow-wrap: anywhere;
  background: var(--paper);
  padding: var(--s2) var(--s3);
  border-radius: var(--radius);
  box-shadow: var(--shadow-popover);
  z-index: 40;
}
.role-tag {
  flex: none;
  white-space: nowrap;
  font-size: 0.75rem;
  font-weight: 600;
  color: var(--muted);
  padding-left: 7px;
  border-left: 1px solid var(--rule-strong);
}
.role-tag[data-role="teacher"] { color: var(--accent); }
.role-tag[data-role="ta"] { color: var(--success); }
.role-tag[data-role="student"] { color: var(--warning); }
.logout {
  color: var(--muted);
  padding: 6px 10px;
  border-radius: var(--radius-sm);
  font-weight: 500;
  transition: color var(--dur-fast) var(--ease-out), background-color var(--dur-fast) var(--ease-out);
}
.logout:enabled:hover {
  color: var(--ink);
  background: var(--surface);
}
@media (max-width: 900px) {
  .bar-inner { gap: var(--s3); }
  .bar-inner nav { padding-left: var(--s3); }
}
@media (max-width: 700px) {
  .bar-inner { flex-wrap: wrap; gap: var(--s2) var(--s3); padding-block: var(--s2); }
  .bar-inner nav { order: 1; width: 100%; border: none; padding: 0; }
  .bar-inner nav a, .bar-inner nav button { padding-inline: 2px; }
  .logout svg { display: none; }
  .identity { padding: 3px 8px; }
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
  .review-topbar .review-path { display: inline-flex; }
  .review-topbar .identity .username { max-width: 15vw; }
  .compact-topbar:not(.review-topbar) .identity .username { max-width: 28vw; }
  .compact-topbar .logout { flex: none; white-space: nowrap; padding-inline: 6px; }
}
@media (max-width: 360px) {
  .review-topbar .identity .username { display: none; }
}
</style>
