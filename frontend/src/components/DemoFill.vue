<script setup lang="ts">
import { ref } from 'vue'
import { demoAccounts } from '../demoAccounts'
import { roleLabel } from '../courseList'

const emit = defineEmits<{ select: [account: typeof demoAccounts[number], password: string] }>()
const demoPassword = ref<HTMLInputElement | null>(null)

function selectDemo(account: typeof demoAccounts[number]) {
  if (!demoPassword.value) return
  emit('select', account, demoPassword.value.value)
  demoPassword.value.value = ''
}
</script>

<template>
  <details class="demo">
    <summary>填充演示账号</summary>
    <label for="seed-password">本地测试密码（可选）</label>
    <input id="seed-password" ref="demoPassword" type="password" autocomplete="off" maxlength="1024">
    <button v-for="account in demoAccounts" :key="account.username" type="button" class="link" @click="selectDemo(account)">
      {{ roleLabel(account.role) }} · {{ account.username }}
    </button>
  </details>
</template>

<style scoped>
.demo label { display: block; margin: var(--s3) 0 var(--s1); font-size: inherit; }
.demo { margin-top: var(--s5); color: var(--muted); font-size: var(--text-xs); }
.demo button { margin: var(--s2) var(--s3) var(--s2) 0; font-size: inherit; }
</style>
