<template>
  <span class="brand">
    <span class="mark" aria-hidden="true">
      <svg width="20" height="20" viewBox="0 0 24 24" fill="none">
        <path d="M3 5.5c3-.8 6 .4 8.5 2.5v11.5C9 17.5 6 16.5 3 17.2V5.5Z" fill="currentColor" opacity=".88" />
        <path d="M12.5 8C15 5.9 18 4.7 21 5.5v11.7c-3-.7-6 .3-8.5 2.3V8Z" fill="currentColor" />
        <path d="M15.2 9.9l3.6 2.2-3.6 2.2V9.9Z" fill="#fff" />
      </svg>
    </span>
    <span class="wordmark">CourseMind</span>
  </span>
</template>

<style scoped>
.brand {
  display: inline-flex;
  gap: var(--s2);
  align-items: center;
  font-size: 1.0625rem;
  font-weight: 700;
  letter-spacing: -.03em;
  color: var(--ink);
}
.mark {
  display: grid;
  place-items: center;
  width: 30px;
  height: 30px;
  border-radius: 8px;
  background: var(--ink);
  color: #fff;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.16), 0 1px 2px rgba(17, 24, 39, 0.18);
}
.wordmark {
  line-height: 1;
}
</style>
