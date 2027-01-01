<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import type { SearchHit } from '../subtitleSearchApi'
import PlayerSidePanel from './PlayerSidePanel.vue'
import { formatHitTime, splitMatch, useSubtitleSearch } from '../useSubtitleSearch'

const props = defineProps<{
  courseId: string
  isCurrentSession: () => boolean
  hasVideo: (id: string) => boolean
  refreshVideos: (hiddenId?: string) => Promise<void>
  openPosition: (videoId: string, seconds: number, signal: AbortSignal) => Promise<void>
  onLocateStart?: () => void
}>()
const emit = defineEmits<{
  denied: [status: 401 | 403]
  'hits-change': [items: SearchHit[]]
}>()
const field = ref<HTMLInputElement>()
const {
  input, keyword, loading, error, result, requestedPage, context, locating, positionError,
  search, toggleContext, locate, cancelLocate, reset,
} = useSubtitleSearch({ ...props, onDenied: status => emit('denied', status) })
const pages = computed(() => result.value ? Math.ceil(result.value.total / result.value.page_size) : 0)

watch(() => result.value?.items ?? [], items => {
  emit('hits-change', items)
}, { immediate: true })

function clear(): void {
  reset()
  emit('hits-change', [])
}

onBeforeUnmount(() => {
  emit('hits-change', [])
  reset()
})

defineExpose({ locate, cancelLocate, clear, focusSearch: () => field.value?.focus({ preventScroll: true }) })
</script>

<template>
  <PlayerSidePanel title="字幕搜索">
    <template #toolbar>
      <form role="search" class="search-form" aria-label="搜索本课程字幕" @submit.prevent="search()">
        <div class="input-wrap">
          <svg class="search-icon" width="15" height="15" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <circle cx="8.5" cy="8.5" r="5.5" />
            <path d="m13 13 4 4" stroke-linecap="round" />
          </svg>
          <input ref="field" v-model="input" type="search" aria-label="字幕关键词"
                 placeholder="输入关键词，回车定位…" autocomplete="off">
        </div>
        <button class="primary" type="submit" :disabled="loading">搜索</button>
      </form>
      <div v-if="result?.total" class="summary">
        <span role="status" class="tabular">找到 <strong>{{ result.total }}</strong> 条匹配</span>
        <nav v-if="pages > 1" aria-label="搜索结果翻页">
          <button class="link" :disabled="result.page <= 1" @click="search(result.page - 1)">上一页</button>
          <span class="tabular">{{ result.page }} / {{ pages }}</span>
          <button class="link" :disabled="result.page >= pages" @click="search(result.page + 1)">下一页</button>
        </nav>
      </div>
    </template>

    <div v-if="error" class="message" role="alert">
      <p>{{ error }}</p>
      <button v-if="keyword" type="button" class="secondary" @click="search(requestedPage)">重新搜索</button>
    </div>
    <div v-else-if="loading" class="sk-list" role="status" aria-label="正在搜索字幕">
      <div v-for="n in 4" :key="n" class="sk-hit" aria-hidden="true">
        <div class="sk-hit-head">
          <div class="skeleton sk-title"></div>
          <div class="skeleton sk-time"></div>
        </div>
        <div class="skeleton sk-line"></div>
        <div class="skeleton sk-line short"></div>
      </div>
    </div>
    <div v-else-if="!result || !result.total" class="message" role="status">
      <span class="empty-icon" aria-hidden="true">
        <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round">
          <circle cx="10.5" cy="10.5" r="6.5" />
          <path d="m15.5 15.5 4.5 4.5" />
        </svg>
      </span>
      <h3>{{ result ? '未找到匹配字幕' : '搜索课程中的知识点' }}</h3>
      <p>{{ result ? '试试更短的关键词或其他说法。' : '命中结果会同步标记在播放器下方的章节轨道上。' }}</p>
    </div>

    <ol v-else class="hits" aria-label="字幕搜索结果">
      <li v-for="hit in result.items" :key="hit.segment_id" class="search-hit">
        <div class="hit-head">
          <h3>{{ hit.video_title }}</h3>
          <button class="hit-time tabular" type="button" :disabled="locating === hit.segment_id"
                  :aria-label="`跳转到${hit.video_title} ${formatHitTime(hit.start_seconds)}`"
                  @click="locate(hit)">
            <svg width="10" height="10" viewBox="0 0 12 12" fill="currentColor" aria-hidden="true"><path d="M2 1v10l9-5z" /></svg>
            {{ locating === hit.segment_id ? '定位中' : formatHitTime(hit.start_seconds) }}
          </button>
        </div>
        <p v-if="positionError?.id === hit.segment_id" class="error" role="alert">{{ positionError.message }}</p>
        <ol v-if="context?.id === hit.segment_id && context.items" class="context-list" aria-label="字幕上下文">
          <li v-for="line in context.items" :key="line.segment_id" :class="{ matched: line.segment_id === hit.segment_id }">
            <div class="stamp">
              <span class="stamp-info tabular">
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
.search-form, .summary, nav, .hit-head, .hit-time, .context-action {
  display: flex;
  align-items: center;
  gap: var(--s2);
}
.input-wrap {
  position: relative;
  flex: 1 1 auto;
  min-width: 0;
}
.search-icon {
  position: absolute;
  left: 11px;
  top: 50%;
  transform: translateY(-50%);
  color: var(--subtle);
  pointer-events: none;
}
.input-wrap input {
  font-size: var(--text-sm);
  padding-left: 34px;
  min-height: 38px;
}
.search-form .primary {
  min-height: 38px;
  padding-inline: 14px;
}
.summary, .context-action, .stamp {
  color: var(--muted);
  font-size: var(--text-xs);
}
.summary {
  margin-top: var(--s2);
  justify-content: space-between;
  flex-wrap: wrap;
}
.summary strong { color: var(--ink); }
nav { gap: var(--s3); }
nav button, .context-action button { min-height: 30px; }
.sk-list {
  display: grid;
  gap: 14px;
  padding: var(--s4);
}
.sk-hit { display: grid; gap: 7px; padding-bottom: 12px; border-bottom: 1px solid var(--rule); }
.sk-hit-head { display: flex; justify-content: space-between; gap: 10px; }
.sk-title { height: 14px; width: 55%; }
.sk-time { height: 22px; width: 56px; }
.sk-line { height: 13px; width: 96%; }
.sk-line.short { width: 68%; }
.message {
  display: grid;
  justify-items: center;
  gap: var(--s2);
  padding: var(--s8) var(--s5);
  color: var(--muted);
  font-size: var(--text-sm);
  text-align: center;
}
.empty-icon {
  display: grid;
  place-items: center;
  width: 52px;
  height: 52px;
  border-radius: 14px;
  background: var(--accent-soft);
  color: var(--accent);
  margin-bottom: var(--s1);
}
.message h3 { color: var(--ink); font-size: var(--text-base); }
.hits, .context-list { margin: 0; padding: 0; list-style: none; }
.search-hit {
  padding: var(--s4) var(--s4) var(--s3);
  overflow-wrap: anywhere;
  font-size: var(--text-sm);
  transition: background-color var(--dur-fast) var(--ease-out);
}
.search-hit:hover { background: var(--canvas); }
.search-hit + .search-hit { border-top: 1px solid var(--rule); }
.hit-head { justify-content: space-between; margin-bottom: var(--s2); }
.hit-head h3 { min-width: 0; font-size: var(--text-sm); font-weight: 600; color: var(--ink); }
.hit-time {
  flex: none;
  gap: 5px;
  min-height: 28px;
  border-radius: var(--radius-sm);
  padding: 2px 8px;
  background: var(--amber-soft);
  color: var(--warning);
  font: 600 var(--text-xs)/1.4 var(--mono);
  transition: background-color var(--dur-fast) var(--ease-out), color var(--dur-fast) var(--ease-out);
}
.hit-time:hover { background: var(--amber); color: var(--paper); }
.excerpt, .context-list p { white-space: pre-wrap; line-height: 1.58; color: var(--ink); }
mark {
  background: var(--amber-soft);
  color: var(--warning);
  border-radius: 4px;
  padding: 1px 3px;
  font-weight: 700;
}
.context-list {
  display: grid;
  gap: 4px;
  margin-top: 4px;
  padding: 6px;
  border-radius: var(--radius);
  background: var(--canvas);
}
.context-list li {
  padding: 7px 9px;
  color: var(--muted);
  border-radius: var(--radius-sm);
}
.context-list li p { color: var(--muted); }
.context-list .matched {
  background: var(--paper);
  box-shadow: var(--shadow-card);
  border-left: 3px solid var(--amber);
}
.context-list .matched p { color: var(--ink); font-weight: 500; }
.stamp {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--s2);
  margin-bottom: 3px;
  font-family: var(--mono);
}
.stamp strong { margin-left: var(--s2); color: var(--warning); font-family: inherit; }
.stamp :deep(.link), .context-action :deep(.link) { font-size: var(--text-xs); }
.context-action { margin-top: 6px; justify-content: space-between; flex-wrap: wrap; }
@media (prefers-reduced-motion: reduce) {
  .search-hit, .hit-time { transition: none; }
}
</style>
