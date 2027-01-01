<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import PlayerSidePanel from './PlayerSidePanel.vue'
import { formatHitTime, splitMatch, useSubtitleSearch } from '../useSubtitleSearch'

const props = defineProps<{
  courseId: string
  isCurrentSession: () => boolean
  hasVideo: (id: string) => boolean
  refreshVideos: (hiddenId?: string) => Promise<void>
  openPosition: (videoId: string, seconds: number, signal: AbortSignal) => Promise<void>
}>()
const emit = defineEmits<{ denied: [status: 401 | 403] }>()
const field = ref<HTMLInputElement>()
const {
  input, keyword, loading, error, result, requestedPage, context, locating, positionError,
  search, toggleContext, locate, reset,
} = useSubtitleSearch({ ...props, onDenied: status => emit('denied', status) })
const pages = computed(() => result.value ? Math.ceil(result.value.total / result.value.page_size) : 0)

onMounted(() => field.value?.focus({ preventScroll: true }))
onBeforeUnmount(reset)
</script>

<template>
  <PlayerSidePanel title="字幕搜索">
    <template #toolbar>
      <form role="search" aria-label="搜索本课程字幕" @submit.prevent="search()">
        <input ref="field" v-model="input" type="search" aria-label="字幕关键词"
               placeholder="搜索本课程字幕" autocomplete="off">
        <button class="primary" type="submit" :disabled="loading">搜索</button>
      </form>
      <div v-if="result?.total" class="summary">
        <span role="status">找到 {{ result.total }} 条字幕</span>
        <nav v-if="pages > 1" aria-label="搜索结果翻页">
          <button class="link" :disabled="result.page <= 1" @click="search(result.page - 1)">上一页</button>
          <span>{{ result.page }} / {{ pages }}</span>
          <button class="link" :disabled="result.page >= pages" @click="search(result.page + 1)">下一页</button>
        </nav>
      </div>
    </template>

    <div v-if="error" class="message" role="alert">
      <p>{{ error }}</p>
      <button v-if="keyword" type="button" class="link" @click="search(requestedPage)">重新搜索</button>
    </div>
    <p v-else-if="loading" class="message" role="status">正在搜索字幕…</p>
    <div v-else-if="!result || !result.total" class="message" role="status">
      <svg width="36" height="36" viewBox="0 0 36 36" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
        <rect x="3" y="5" width="28" height="22" rx="4" />
        <path d="M8 12h18M8 18h7M8 22h5M29 28l4 4" stroke-linecap="round" />
        <circle cx="24" cy="23" r="7" fill="var(--paper)" />
      </svg>
      <h3>{{ result ? '未找到匹配字幕' : '搜索课程中的知识点' }}</h3>
      <p>{{ result ? '试试更短的关键词或其他说法。' : '输入关键词，查找讲解并跳到对应时间。' }}</p>
    </div>

    <ol v-else class="hits" aria-label="字幕搜索结果">
      <li v-for="hit in result.items" :key="hit.segment_id" class="search-hit">
        <div class="hit-head">
          <h3>{{ hit.video_title }}</h3>
          <button class="hit-time" type="button" :disabled="locating === hit.segment_id"
                  :aria-label="`跳转到${hit.video_title} ${formatHitTime(hit.start_seconds)}`"
                  @click="locate(hit)">
            <svg width="12" height="12" viewBox="0 0 12 12" fill="currentColor" aria-hidden="true"><path d="M2 1v10l9-5z" /></svg>
            {{ locating === hit.segment_id ? '定位中' : formatHitTime(hit.start_seconds) }}
          </button>
        </div>
        <p v-if="positionError?.id === hit.segment_id" class="error" role="alert">{{ positionError.message }}</p>
        <ol v-if="context?.id === hit.segment_id && context.items" class="context-list" aria-label="字幕上下文">
          <li v-for="line in context.items" :key="line.segment_id" :class="{ matched: line.segment_id === hit.segment_id }">
            <div class="stamp">
              <span class="stamp-info">
                {{ formatHitTime(line.start_seconds) }}
                <strong v-if="line.segment_id === hit.segment_id">命中字幕</strong>
              </span>
              <slot
                name="feedback"
                :segment="{
                  segment_id: line.segment_id,
                  video_id: hit.video_id,
                  video_title: hit.video_title,
                  text: line.text,
                  start_seconds: line.start_seconds,
                }"
              />
            </div>
            <p>{{ line.text }}</p>
          </li>
        </ol>
        <p v-else class="excerpt">
          <template v-for="(part, i) in splitMatch(hit.text, keyword)" :key="i"><mark v-if="i % 2">{{ part }}</mark><template v-else>{{ part }}</template></template>
        </p>
        <div class="context-action">
          <button class="link" type="button" :disabled="locating === hit.segment_id"
                  :aria-expanded="context?.id === hit.segment_id && !context.error"
                  @click="toggleContext(hit)">
            {{ context?.id !== hit.segment_id ? '展开上下文' : context.error ? '重新加载' : '收起上下文' }}
          </button>
          <span v-if="context?.id === hit.segment_id && !context.items" role="status">
            {{ context.error || '加载中…' }}
          </span>
          <slot
            v-if="!(context?.id === hit.segment_id && context.items)"
            name="feedback"
            :segment="{
              segment_id: hit.segment_id,
              video_id: hit.video_id,
              video_title: hit.video_title,
              text: hit.text,
              start_seconds: hit.start_seconds,
            }"
          />
        </div>
      </li>
    </ol>
  </PlayerSidePanel>
</template>

<style scoped>
form, .summary, nav, .hit-head, .hit-time, .context-action {
  display: flex;
  align-items: center;
  gap: var(--s2);
}
input { font-size: var(--text-base); }
.summary, .context-action, .stamp {
  color: var(--muted);
  font-size: var(--text-xs);
  font-variant-numeric: tabular-nums;
}
.summary {
  margin-top: var(--s2);
  justify-content: space-between;
  flex-wrap: wrap;
}
nav { gap: var(--s3); }
nav button, .context-action button { min-height: 32px; }
.message {
  display: grid;
  justify-items: center;
  gap: var(--s2);
  padding: var(--s8) var(--s4);
  color: var(--muted);
  font-size: var(--text-sm);
  text-align: center;
}
.message svg { color: var(--accent); margin-bottom: var(--s2); }
.message h3 { color: var(--ink); font-size: var(--text-base); }
.hits, .context-list { margin: 0; padding: 0; list-style: none; }
.search-hit {
  padding: var(--s4) var(--s5) var(--s3);
  overflow-wrap: anywhere;
  font-size: var(--text-sm);
}
.search-hit + .search-hit { border-top: var(--border); }
.hit-head { justify-content: space-between; margin-bottom: var(--s2); }
.hit-head h3 { min-width: 0; font-size: var(--text-sm); }
.hit-time {
  flex: none;
  gap: var(--s1);
  min-height: 32px;
  border-radius: var(--radius-sm);
  padding: var(--s1) var(--s2);
  background: var(--accent-soft);
  color: var(--accent);
  font: 600 var(--text-sm)/1.4 var(--mono);
}
.hit-time:hover { background: var(--accent); color: var(--paper); }
.excerpt, .context-list p { white-space: pre-wrap; }
mark { background: var(--warning-soft); color: var(--warning); font-weight: 700; }
.context-list li { padding: var(--s2) var(--s3); color: var(--muted); }
.context-list .matched { border-radius: var(--radius-sm); background: var(--accent-soft); color: var(--ink); }
.stamp {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--s2);
  margin-bottom: var(--s1);
}
.stamp strong { margin-left: var(--s2); color: var(--accent); }
.stamp :deep(.link), .context-action :deep(.link) { font-size: var(--text-xs); }
.context-action { margin-top: var(--s1); justify-content: space-between; flex-wrap: wrap; }
</style>
