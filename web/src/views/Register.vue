<script setup>
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import AuthFrame from '../components/AuthFrame.vue'
import { api } from '../api'
import { useAuth } from '../useAuth'

const router = useRouter()
const auth = useAuth()

const username = ref('')
const displayName = ref('')
const password = ref('')
const showPassword = ref(false)
const confirm = ref('')
const error = ref('')
const loading = ref(false)

const mismatch = computed(() => Boolean(confirm.value) && password.value !== confirm.value)

async function submit() {
  if (loading.value) return
  error.value = ''
  if (mismatch.value) {
    error.value = '两次输入的密码不一致'
    return
  }
  loading.value = true
  try {
    const body = await api.auth.register(username.value, password.value, displayName.value)
    auth.setUser(body.user)
    router.replace(auth.has('admin.dashboard') ? '/admin/dashboard' : '/')
  } catch (e) {
    error.value = e.message || '注册失败'
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <AuthFrame title="创建账号" subtitle="注册后可登录查看自己的问答记录。">
    <form :aria-busy="loading" @submit.prevent="submit">
      <div class="field-group">
        <label class="field" for="reg-user">用户名</label>
        <input
          id="reg-user"
          aria-describedby="reg-user-hint"
          v-model="username"
          class="input"
          name="username"
          autocomplete="username"
          minlength="3" maxlength="32" required
          spellcheck="false"
          placeholder="以英文字母开头"
          :disabled="loading"
        />
        <div class="field-hint" id="reg-user-hint">3–32 位，可用英文字母、数字和 _ . -</div>
      </div>

      <div class="field-group">
        <label class="field" for="reg-disp">显示名（可选）</label>
        <input
          id="reg-disp"
          autocomplete="nickname"
          v-model="displayName"
          class="input"
          maxlength="40"
          placeholder="希望别人看到的名字"
          :disabled="loading"
        />
      </div>

      <div class="field-group">
        <label class="field" for="reg-pass">密码</label>
        <input
          id="reg-pass"
          aria-describedby="reg-pass-hint"
          v-model="password"
          class="input"
          :type="showPassword ? 'text' : 'password'"
          name="password"
          autocomplete="new-password"
          minlength="8" required
          :disabled="loading"
        />
        <div class="field-hint" id="reg-pass-hint">至少 8 位，不能是单一重复字符。</div>
      </div>

      <div class="field-group">
        <label class="field" for="reg-pass2">确认密码</label>
        <input
          id="reg-pass2"
          :aria-invalid="Boolean(mismatch)"
          :aria-describedby="mismatch ? 'reg-pass-error' : undefined"
          v-model="confirm"
          class="input"
          :type="showPassword ? 'text' : 'password'"
          autocomplete="new-password"
          minlength="8" required
          :disabled="loading"
        />
        <div v-if="mismatch" id="reg-pass-error" class="field-hint err-text">两次输入的密码不一致</div>
      </div>

      <label class="show-password">
        <input v-model="showPassword" type="checkbox" :disabled="loading" />显示密码
      </label>
      <div v-if="error" class="state-err" role="alert">
        <span class="strong">注册失败</span>
        <span class="login-err-detail">{{ error }}</span>
      </div>
      <div class="auth-actions">
        <router-link to="/admin/login">去登录</router-link>
        <button class="btn primary" type="submit" :disabled="loading || mismatch">{{ loading ? '正在创建…' : '注册并登录' }}</button>
      </div>
    </form>
  </AuthFrame>
</template>
