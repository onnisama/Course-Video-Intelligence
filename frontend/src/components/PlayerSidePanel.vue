<script setup lang="ts">
defineProps<{
  title: string
  headingId: string
  meta?: string
}>()
</script>

<template>
  <!-- Extensible side container: future search/chapters can plug into header-extra, toolbar, or body without altering the layout shell. -->
  <aside class="side-panel" :aria-labelledby="headingId">
    <header class="panel-head">
      <div class="panel-title">
        <h2 :id="headingId">{{ title }}</h2>
        <span v-if="meta" class="panel-meta">{{ meta }}</span>
      </div>
      <div v-if="$slots['header-extra']" class="panel-extra">
        <slot name="header-extra" />
      </div>
    </header>
    <div v-if="$slots.toolbar" class="panel-toolbar">
      <slot name="toolbar" />
    </div>
    <div class="panel-body">
      <slot />
    </div>
  </aside>
</template>

<style scoped>
.side-panel {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  background: var(--paper);
  border: var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow);
  overflow: hidden;
}
.panel-head {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--s3);
  padding: var(--s4) var(--s5);
  border-bottom: var(--border);
  background: var(--paper);
}
.panel-title {
  display: flex;
  align-items: baseline;
  gap: var(--s2);
  min-width: 0;
}
.panel-title h2 {
  font-size: var(--text-base);
  font-weight: 700;
}
.panel-meta {
  flex: none;
  color: var(--muted);
  font-size: var(--text-xs);
  font-variant-numeric: tabular-nums;
}
.panel-extra {
  flex: none;
  display: flex;
  align-items: center;
  gap: var(--s2);
}
.panel-toolbar {
  flex: none;
  padding: var(--s3) var(--s5);
  border-bottom: var(--border);
  background: var(--canvas);
}
.panel-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-width: thin;
}
</style>
