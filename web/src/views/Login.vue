<script setup>
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '../api'

const router = useRouter()
const username = ref('admin')
const password = ref('')
const error = ref('')
const loading = ref(false)

async function submit() {
  error.value = ''
  loading.value = true
  try {
    await api.auth.login(username.value, password.value)
    router.replace('/admin/dashboard')
  } catch (e) {
    error.value = e.message || '登录失败'
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="login-wrap">
    <form class="login-card" @submit.prevent="submit">
      <h1>民法典智能问答</h1>
      <div class="login-sub">ADMIN CONSOLE</div>
      <label>
        <span>用户名</span>
        <input v-model="username" autocomplete="username" />
      </label>
      <label>
        <span>密码</span>
        <input v-model="password" type="password" autocomplete="current-password" />
      </label>
      <div v-if="error" class="login-error">{{ error }}</div>
      <button :disabled="loading">{{ loading ? '登录中…' : '登录' }}</button>
      <router-link class="login-back" to="/">← 返回问答页</router-link>
    </form>
  </div>
</template>

<style scoped>
.login-wrap { min-height: 100vh; display: grid; place-items: center; background: var(--bg); }
.login-card { width: 320px; display: flex; flex-direction: column; gap: 14px;
  padding: 28px; border: 1px solid var(--line); border-radius: 12px; background: var(--panel); }
.login-card h1 { font-size: 18px; margin: 0; }
.login-sub { font-size: 11px; letter-spacing: .12em; color: var(--muted); }
label { display: flex; flex-direction: column; gap: 6px; font-size: 12px; color: var(--muted); }
input { padding: 8px 10px; border: 1px solid var(--line); border-radius: 6px;
  background: var(--bg); color: var(--text); }
button { padding: 9px; border: 0; border-radius: 6px; background: var(--accent); color: #fff; cursor: pointer; }
button:disabled { opacity: .6; cursor: default; }
.login-error { color: var(--bad); font-size: 12px; }
.login-back { font-size: 12px; color: var(--muted); text-align: center; }
</style>
