<script setup>
import { ref } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import AuthFrame from '../components/AuthFrame.vue'
import { api, internalReturnPath, workspaceEntry } from '../api'
import { useAuth } from '../useAuth'

const router = useRouter()
const route = useRoute()
const auth = useAuth()
const username = ref('')
const password = ref('')
const showPassword = ref(false)
const error = ref('')
const loading = ref(false)

async function submit() {
  if (loading.value) return
  error.value = ''
  loading.value = true
  try {
    const body = await api.auth.login(username.value, password.value)
    // 登录响应已带完整 user（含 permissions/menus），直接灌进全局状态，
    // 省掉一次 /auth/me 往返；路由守卫随后就能立刻做权限判断。
    auth.setUser(body.user)
    // 被守卫拦下来的用户带 next 回来：登录后回到他原本想去的页面，而不是概览。
    const next = internalReturnPath(route.query.next, workspaceEntry(auth))
    router.replace(next)
  } catch (e) {
    // 登录接口自身的 401 是「密码错误」，api.js 不会跳转，必须在这里把原因显示出来
    error.value = e.message || '登录失败'
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <AuthFrame title="登录账号" subtitle="查看问答记录，继续上次的咨询。">
    <form :aria-busy="loading" @submit.prevent="submit">
      <div class="field-group">
        <label class="field" for="login-user">用户名</label>
        <input
          id="login-user"
          v-model="username"
          class="input"
          name="username"
          autocomplete="username"
          required
          spellcheck="false"
          :disabled="loading"
        />
      </div>

      <div class="field-group">
        <label class="field" for="login-pass">密码</label>
        <input
          id="login-pass"
          v-model="password"
          class="input"
          :type="showPassword ? 'text' : 'password'"
          name="password"
          autocomplete="current-password"
          required
          :disabled="loading"
        />
      </div>
      <label class="show-password">
        <input v-model="showPassword" type="checkbox" :disabled="loading" />显示密码
      </label>
      <div v-if="error" class="state-err" role="alert">
        <span class="strong">登录失败</span>
        <span class="login-err-detail">{{ error }}</span>
      </div>
      <div class="auth-actions">
        <router-link to="/admin/register">创建账号</router-link>
        <button class="btn primary" type="submit" :disabled="loading">{{ loading ? '正在验证…' : '登录' }}</button>
      </div>
    </form>
  </AuthFrame>
</template>
