<script setup lang="ts">
import { computed, ref } from 'vue'

interface SampleCue {
  id: string
  time: string
  seconds: number
  chapterIndex: number
  chapterTitle: string
  before: string
  match?: string
  after: string
}

const TOTAL_SECONDS = 360
const CHAPTERS = [
  { id: 'ch-1', title: '时域信号回顾', range: '00:00 – 02:10', start: 0, end: 130 },
  { id: 'ch-2', title: '傅里叶变换推导', range: '02:10 – 04:40', start: 130, end: 280 },
  { id: 'ch-3', title: '频谱峰值解读', range: '04:40 – 06:00', start: 280, end: 360 },
]
const CUES: SampleCue[] = [
  {
    id: 'c1',
    time: '01:48',
    seconds: 108,
    chapterIndex: 0,
    chapterTitle: '时域信号回顾',
    before: '一段连续声音信号，在时域上包含了哪些频率成分？',
    after: '',
  },
  {
    id: 'c2',
    time: '02:18',
    seconds: 138,
    chapterIndex: 1,
    chapterTitle: '傅里叶变换推导',
    before: '通过',
    match: '傅里叶变换',
    after: '，我们可以把信号从时域映射到频域。',
  },
  {
    id: 'c3',
    time: '04:52',
    seconds: 292,
    chapterIndex: 2,
    chapterTitle: '频谱峰值解读',
    before: '频谱上的每一个显著峰值，都对应主要的频率分量。',
    after: '',
  },
]

const activeIndex = ref(1)
const activeCue = computed(() => CUES[activeIndex.value])
const playheadPct = computed(() => (activeCue.value.seconds / TOTAL_SECONDS) * 100)
const hitPinPct = (138 / TOTAL_SECONDS) * 100

function selectCue(index: number) {
  activeIndex.value = index
}
</script>

<template>
  <figure class="studio-preview" aria-label="CourseMind 交互式字幕与章节预览示例">
    <div class="preview-head">
      <div class="preview-course">
        <span class="live-dot" aria-hidden="true"></span>
        <span>信号与系统 · 第 04 讲</span>
      </div>
      <span class="preview-clock tabular">{{ activeCue.time }} / 06:00</span>
    </div>

    <div class="preview-stage">
      <div class="stage-meta">
        <span class="stage-chip">当前章节</span>
        <strong>{{ activeCue.chapterTitle }}</strong>
      </div>
      <div class="track-wrap" role="group" aria-label="模拟章节进度轨道">
        <div class="track-segments">
          <button
            v-for="(chapter, idx) in CHAPTERS"
            :key="chapter.id"
            type="button"
            class="track-seg"
            :class="{ active: idx === activeCue.chapterIndex, passed: idx < activeCue.chapterIndex }"
            :style="{ flex: chapter.end - chapter.start }"
            :aria-label="`切换到章节：${chapter.title}（${chapter.range}）`"
            :aria-pressed="idx === activeCue.chapterIndex"
            @click="selectCue(idx)"
          >
            <span
              class="seg-fill"
              :style="{
                width: idx < activeCue.chapterIndex
                  ? '100%'
                  : idx === activeCue.chapterIndex
                    ? `${Math.min(100, Math.max(8, ((activeCue.seconds - chapter.start) / (chapter.end - chapter.start)) * 100))}%`
                    : '0%',
              }"
            ></span>
          </button>
        </div>
        <span class="hit-pin" :style="{ left: `${hitPinPct}%` }" title="关键词命中：傅里叶变换" aria-hidden="true"></span>
        <span class="playhead" :style="{ left: `${playheadPct}%` }" aria-hidden="true"></span>
      </div>
      <div class="track-legend">
        <span v-for="(chapter, idx) in CHAPTERS" :key="chapter.id" :class="{ active: idx === activeCue.chapterIndex }">
          {{ chapter.title }}
        </span>
      </div>
    </div>

    <div class="preview-search-bar">
      <svg width="13" height="13" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
        <circle cx="8.5" cy="8.5" r="5.5" />
        <path d="m13 13 4 4" stroke-linecap="round" />
      </svg>
      <span>检索示例</span>
      <span class="query-text">“傅里叶变换”</span>
      <span class="hit-count tabular">1 处时间轴锚点</span>
    </div>

    <ol class="preview-cues">
      <li v-for="(cue, idx) in CUES" :key="cue.id">
        <button
          type="button"
          class="cue-row"
          :class="{ active: idx === activeIndex }"
          :aria-pressed="idx === activeIndex"
          @click="selectCue(idx)"
        >
          <time class="tabular">{{ cue.time }}</time>
          <span class="cue-text">
            {{ cue.before }}<mark v-if="cue.match">{{ cue.match }}</mark>{{ cue.after }}
          </span>
        </button>
      </li>
    </ol>
    <figcaption class="preview-caption">点击任意字幕行或章节段，实时联动定位（合成演示数据）</figcaption>
  </figure>
</template>

<style scoped>
.studio-preview {
  margin-top: var(--s8);
  background: var(--paper);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-popover);
  overflow: hidden;
  max-width: 560px;
}
.preview-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--s3);
  padding: 12px 16px;
  border-bottom: 1px solid var(--rule);
  font-size: var(--text-xs);
  color: var(--muted);
}
.preview-course {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-weight: 600;
  color: var(--ink);
}
.live-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--accent);
}
.preview-clock {
  font-family: var(--mono);
  font-size: 0.75rem;
  color: var(--subtle);
}
.preview-stage {
  background: var(--stage-bg);
  padding: 16px 18px 14px;
  color: #f3f4f6;
}
.stage-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 16px;
  font-size: var(--text-xs);
}
.stage-chip {
  padding: 2px 7px;
  border-radius: 5px;
  background: rgba(255, 255, 255, 0.12);
  color: rgba(255, 255, 255, 0.8);
  font-weight: 500;
}
.stage-meta strong {
  font-weight: 600;
  letter-spacing: -.01em;
}
.track-wrap {
  position: relative;
  padding-block: 10px 6px;
}
.track-segments {
  display: flex;
  gap: 3px;
  height: 8px;
}
.track-seg {
  position: relative;
  height: 100%;
  border-radius: 4px;
  background: rgba(255, 255, 255, 0.16);
  overflow: hidden;
  transition: transform var(--dur-fast) var(--ease-out), background-color var(--dur-fast) var(--ease-out);
}
.track-seg:hover {
  transform: scaleY(1.35);
  background: rgba(255, 255, 255, 0.24);
}
.track-seg.active {
  background: rgba(255, 255, 255, 0.22);
}
.seg-fill {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: #60a5fa;
  transition: width 280ms var(--ease-out);
}
.track-seg.active .seg-fill {
  background: #3b82f6;
}
.hit-pin {
  position: absolute;
  top: 0;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #f59e0b;
  transform: translateX(-50%);
  box-shadow: 0 0 0 2px var(--stage-bg);
}
.playhead {
  position: absolute;
  top: 7px;
  width: 3px;
  height: 14px;
  border-radius: 2px;
  background: #ffffff;
  transform: translateX(-50%);
  box-shadow: 0 1px 4px rgba(0, 0, 0, 0.45);
  transition: left 280ms var(--ease-out);
  pointer-events: none;
}
.track-legend {
  display: flex;
  justify-content: space-between;
  gap: var(--s2);
  margin-top: 8px;
  font-size: 0.72rem;
  color: rgba(255, 255, 255, 0.52);
}
.track-legend .active {
  color: #ffffff;
  font-weight: 600;
}
.preview-search-bar {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 9px 16px;
  background: var(--canvas);
  border-bottom: 1px solid var(--rule);
  font-size: 0.75rem;
  color: var(--muted);
}
.query-text {
  color: var(--warning);
  font-weight: 650;
}
.hit-count {
  margin-left: auto;
  color: var(--warning);
  font-weight: 600;
}
.preview-cues {
  list-style: none;
  margin: 0;
  padding: 8px;
  display: grid;
  gap: 3px;
}
.cue-row {
  width: 100%;
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  align-items: baseline;
  gap: 12px;
  padding: 10px 12px;
  border-radius: var(--radius);
  text-align: left;
  border-left: 3px solid transparent;
  transition: background-color var(--dur-fast) var(--ease-out), border-color var(--dur-fast) var(--ease-out);
}
.cue-row:hover {
  background: var(--canvas);
}
.cue-row.active {
  background: var(--accent-soft);
  border-left-color: var(--accent);
}
.cue-row time {
  font-family: var(--mono);
  font-size: 0.75rem;
  font-weight: 600;
  color: var(--subtle);
}
.cue-row.active time {
  color: var(--accent);
}
.cue-text {
  font-size: var(--text-sm);
  line-height: 1.5;
  color: var(--muted);
}
.cue-row.active .cue-text {
  color: var(--ink);
  font-weight: 600;
}
mark {
  background: var(--amber-soft);
  color: var(--warning);
  border-radius: 4px;
  padding: 1px 4px;
  font-weight: 700;
}
.preview-caption {
  padding: 8px 16px 11px;
  border-top: 1px solid var(--rule);
  font-size: 0.72rem;
  color: var(--subtle);
  text-align: right;
}
@media (prefers-reduced-motion: reduce) {
  .seg-fill, .playhead, .track-seg, .cue-row { transition: none; }
}
</style>
