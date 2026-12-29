<script setup lang="ts">
import { computed } from 'vue'
import { coursePhoto } from '../courseList'

const props = defineProps<{ title: string }>()
const source = computed(() => new URL(`../assets/courses/${coursePhoto(props.title)}.jpg`, import.meta.url).href)
</script>

<template>
  <img class="cover" :src="source" alt="" loading="lazy" decoding="async">
</template>

<style scoped>
.cover { display: block; width: 100%; height: 148px; object-fit: cover; background: var(--surface); }
</style>
