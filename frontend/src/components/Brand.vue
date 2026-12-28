<template>
  <span class="brand">
    <svg width="32" height="32" viewBox="0 0 32 32" fill="currentColor" aria-hidden="true">
      <path d="M1 6Q8 5 14 10V29Q8 24 1 25Z"/>
      <path d="M17 10Q23 5 31 6V25Q23 24 17 29Z" fill-rule="evenodd"/>
      <path d="M20 12L27 16L20 20Z" fill="var(--paper)"/>
    </svg>
    CourseMind
  </span>
</template>

<style scoped>
.brand {
  display: inline-flex;
  gap: var(--s2);
  align-items: center;
  font-size: var(--text-xl);
  font-weight: 700;
  letter-spacing: -.045em;
}
svg { color: var(--accent); }
</style>
