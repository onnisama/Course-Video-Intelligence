<script setup lang="ts">
import { computed } from 'vue'
import { coursePhoto } from '../courseList'

const props = defineProps<{ title: string }>()
const source = computed(() => new URL(`../assets/courses/${coursePhoto(props.title)}.jpg`, import.meta.url).href)
</script>

<template>
  <div class="cover-frame">
    <img class="cover" :src="source" alt="" loading="lazy" decoding="async">
    <span class="vignette" aria-hidden="true"></span>
    <slot />
  </div>
</template>

<style scoped>
.cover-frame {
  position: relative;
  overflow: hidden;
  background: var(--surface);
  height: 148px;
}
.cover {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
  transition: transform 320ms var(--ease-out);
}
.vignette {
  position: absolute;
  inset: 0;
  background: linear-gradient(180deg, rgba(17, 24, 39, 0.16) 0%, transparent 45%, rgba(17, 24, 39, 0.28) 100%);
  pointer-events: none;
}
@media (prefers-reduced-motion: reduce) {
  .cover { transition: none; }
}
</style>
