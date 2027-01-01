<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'

import {
  handleDialogKeydown,
  keepFocusInDialog,
  restoreFocusTarget,
} from '../dialogFocus'
import type { StudentFeedbackTarget } from '../useStudentFeedback'

const props = defineProps<{
  target: StudentFeedbackTarget | null
  content: string
  trimmedLength: number
  maxLength: number
  submitting: boolean
  error: string
}>()

const emit = defineEmits<{
  'update:content': [value: string]
  submit: []
  close: []
}>()

const dialogRef = ref<HTMLElement | null>(null)
const textarea = ref<HTMLTextAreaElement | null>(null)
const targetLabel = computed(() => props.target?.targetType === 'chapter' ? '章节' : '字幕片段')
const overLimit = computed(() => props.trimmedLength > props.maxLength)

let previousFocus: HTMLElement | null = null
let listenersAttached = false

function onWindowKeydown(event: KeyboardEvent): void {
  if (!props.target) return
  handleDialogKeydown({
    event,
    dialog: dialogRef.value,
    activeElement: document.activeElement,
    submitting: props.submitting,
    onClose: () => emit('close'),
  })
}

function onDocumentFocusIn(event: FocusEvent): void {
  if (!props.target) return
  keepFocusInDialog(
    dialogRef.value,
    event.target instanceof Node ? event.target : null,
    props.submitting ? dialogRef.value : textarea.value,
  )
}

function attachListeners(): void {
  if (listenersAttached) return
  window.addEventListener('keydown', onWindowKeydown, true)
  document.addEventListener('focusin', onDocumentFocusIn, true)
  listenersAttached = true
}

function detachListeners(): void {
  if (!listenersAttached) return
  window.removeEventListener('keydown', onWindowKeydown, true)
  document.removeEventListener('focusin', onDocumentFocusIn, true)
  listenersAttached = false
}

watch(() => props.target, async (next, prev) => {
  if (next && !prev) {
    previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null
    attachListeners()
    await nextTick()
    if (props.target) {
      textarea.value?.focus()
    }
  } else if (!next && prev) {
    detachListeners()
    const focusToRestore = previousFocus
    previousFocus = null
    await nextTick()
    restoreFocusTarget(focusToRestore)
  }
})

watch(
  [() => props.submitting, () => props.error],
  async ([submitting, error], [prevSubmitting]) => {
    if (!props.target || submitting) return
    if (!prevSubmitting && !error) return
    await nextTick()
    if (props.target && !props.submitting && textarea.value && !textarea.value.disabled) {
      textarea.value.focus()
    }
  },
)

onBeforeUnmount(() => {
  detachListeners()
  previousFocus = null
})

function handleBackdropClick(): void {
  if (!props.submitting) emit('close')
}

function handleInput(event: Event): void {
  const el = event.currentTarget
  if (el instanceof HTMLTextAreaElement) {
    emit('update:content', el.value)
  }
}
</script>

<template>
  <div
    v-if="target"
    class="backdrop"
    role="presentation"
    @click.self="handleBackdropClick"
  >
    <div
      ref="dialogRef"
      class="dialog"
      tabindex="-1"
      role="dialog"
      aria-modal="true"
      aria-labelledby="student-feedback-dialog-title"
    >
      <header class="dialog-head">
        <div class="head-meta">
          <span class="badge">{{ targetLabel }}</span>
          <h2 id="student-feedback-dialog-title">提交错误反馈</h2>
        </div>
        <button
          type="button"
          class="close-btn"
          :disabled="submitting"
          aria-label="关闭反馈弹窗"
          @click="emit('close')"
        >
          <svg aria-hidden="true" width="18" height="18" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8">
            <path d="M5 5l10 10M15 5 5 15" stroke-linecap="round" />
          </svg>
        </button>
      </header>

      <div class="target-box">
        <p class="target-title">{{ target.title }}</p>
        <p class="target-excerpt">{{ target.excerpt }}</p>
      </div>

      <form class="dialog-form" @submit.prevent="emit('submit')">
        <div class="field">
          <div class="label-row">
            <label for="student-feedback-content">错误说明</label>
            <span class="counter" :class="{ over: overLimit }" aria-live="polite">
              {{ trimmedLength }} / {{ maxLength }}
            </span>
          </div>
          <textarea
            id="student-feedback-content"
            ref="textarea"
            :value="content"
            :disabled="submitting"
            rows="4"
            placeholder="请说明识别错误、时间戳不符或摘要问题（1–200 字）"
            @input="handleInput"
          />
          <p class="hint">提交后将关联当前{{ targetLabel }}，教师或助教可在课程反馈列表中查看并处理。</p>
        </div>

        <p v-if="error" class="error" role="alert">{{ error }}</p>

        <div class="dialog-actions">
          <button type="button" class="secondary" :disabled="submitting" @click="emit('close')">
            取消
          </button>
          <button type="submit" class="primary" :disabled="submitting">
            {{ submitting ? '提交中…' : '提交反馈' }}
          </button>
        </div>
      </form>
    </div>
  </div>
</template>

<style scoped>
.backdrop {
  position: fixed;
  inset: 0;
  z-index: 40;
  display: grid;
  place-items: center;
  padding: var(--s4);
  background: rgb(20 33 57 / 42%);
}
.dialog {
  width: min(520px, calc(100vw - 2 * var(--s4)));
  max-height: calc(100svh - 2 * var(--s4));
  overflow-y: auto;
  display: grid;
  gap: var(--s4);
  padding: var(--s5);
  background: var(--paper);
  border: var(--border);
  border-radius: var(--radius-lg);
  box-shadow: 0 18px 40px rgb(20 33 57 / 18%);
}
.dialog-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--s3);
}
.head-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--s2);
  min-width: 0;
}
.head-meta h2 {
  font-size: var(--text-lg);
}
.close-btn {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  border-radius: var(--radius-sm);
  color: var(--muted);
}
.close-btn:enabled:hover {
  background: var(--surface);
  color: var(--ink);
}
.target-box {
  display: grid;
  gap: var(--s1);
  padding: var(--s3);
  border-radius: var(--radius);
  background: var(--canvas);
  border: var(--border);
  min-width: 0;
}
.target-title {
  font-size: var(--text-xs);
  font-weight: 600;
  color: var(--muted);
  overflow-wrap: anywhere;
}
.target-excerpt {
  font-size: var(--text-sm);
  color: var(--ink);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.dialog-form {
  display: grid;
  gap: var(--s4);
}
.label-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--s2);
}
.counter {
  font-size: var(--text-xs);
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}
.counter.over {
  color: var(--error);
  font-weight: 600;
}
textarea {
  font: inherit;
  color: inherit;
  width: 100%;
  min-height: 112px;
  padding: var(--s3);
  resize: vertical;
  border: 1px solid var(--control-line);
  border-radius: var(--radius);
  background: var(--paper);
  box-shadow: var(--shadow);
  line-height: 1.55;
}
textarea:disabled {
  background: var(--surface);
}
textarea::placeholder {
  color: var(--muted);
}
.dialog-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: var(--s3);
}
</style>
