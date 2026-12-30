<script setup lang="ts">
defineProps<{ title: string }>()
</script>

<template>
  <aside class="side-panel" :aria-label="title">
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
  flex: 1 1 auto;
  min-width: 0;
  min-height: 0;
}
.panel-toolbar {
  flex: none;
  padding: var(--s3) var(--s4);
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
