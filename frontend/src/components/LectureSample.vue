<template>
  <figure>
    <figcaption>合成字幕示例</figcaption>
    <p><time datetime="PT2M12S">02:12</time>一段声音，包含了哪些频率？</p>
    <p class="current"><time datetime="PT2M18S">02:18</time>傅里叶变换把信号从时域转换到频域。</p>
    <p><time datetime="PT2M24S">02:24</time>频谱上的峰值对应主要的频率成分。</p>
  </figure>
  <svg class="waves" viewBox="0 0 800 360" preserveAspectRatio="none" fill="none" aria-hidden="true">
    <defs>
      <pattern id="grid" width="36" height="36" patternUnits="userSpaceOnUse">
        <circle cx="1" cy="1" r="1" fill="currentColor" opacity=".23" />
      </pattern>
    </defs>
    <rect width="800" height="360" fill="url(#grid)" />
    <g stroke="currentColor" stroke-width="1.1">
      <path v-for="i in 44" :key="i" :opacity=".8 - i * .014"
            :d="`M-5 ${185+i*3} C160 ${185-i*6} 215 ${335+i*3} 407 ${145+i*3}
                S625 ${150+i*6} 805 ${82+i*4}`" />
      <path d="M407 26V336" stroke-dasharray="3 5" opacity=".65" />
      <circle cx="407" cy="148" r="12" fill="var(--paper)" opacity=".65"/>
      <circle cx="407" cy="148" r="5" fill="currentColor"/>
    </g>
  </svg>
</template>

<style scoped>
figure { margin-top: var(--s10); color: var(--muted); }
figcaption { font-size: var(--text-xs); margin-bottom: var(--s3); }
p { display: flex; align-items: baseline; gap: var(--s5); padding-block: var(--s3); }
time { font: var(--text-sm) var(--mono); }
.current { color: var(--accent); font-weight: 600; }
.waves { position: absolute; bottom: 0; left: 0; width: 100%; height: 37%; color: var(--accent); }
</style>
