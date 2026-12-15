<script setup>
/**
 * 注册页。
 *
 * 版式与 Login.vue 同源（两栏 + 左栏说明 + 右栏表单），因为它们是同一件事的
 * 两面：进入系统的两条路径不该长得像两个产品。颜色一律来自 tokens。
 *
 * 语义要点：
 *   - 注册成功后后端**直接签发会话**并设置 Cookie，因此这里 replace 到概览，
 *     不要求用户再输一次密码（减少一次可失败的操作）。
 *   - 后端 `auth.allow_register=false` 时返回 403，文案要解释「请联系管理员」，
 *     而不是显示「注册失败」让人反复重试一个永远失败的按钮。
 */
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '../api'
import { useAuth } from '../useAuth'

const router = useRouter()
const auth = useAuth()

const username = ref('')
const displayName = ref('')
const password = ref('')
const confirm = ref('')
const error = ref('')
const loading = ref(false)

const mismatch = computed(() => confirm.value && password.value !== confirm.value)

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
    router.replace('/admin/dashboard')
  } catch (e) {
    error.value = e.message || '注册失败'
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="login-shell">
    <section class="login-intro">
      <div class="login-brand">
        <span class="seal" aria-hidden="true">典</span>
        <div>
          <div class="login-brand-name">民法典智能问答</div>
          <div class="login-sub">注册账号</div>
        </div>
      </div>

      <h1 class="login-title">
        注册后即可<span class="accent-text">保存会话</span>，<br />
        并在多轮追问中衔接上下文。
      </h1>

      <p class="login-muted">
        不注册也能问答：匿名会话会保存 30 天。注册的作用是让会话归属到你的账号，
        换浏览器后仍能找回，且历史记录不会被同一台设备上的其他人看到。
      </p>

      <dl class="login-facts">
        <div class="login-fact">
          <dt>身份</dt>
          <dd>新注册账号默认「普通用户」角色，可问答与查看本人会话</dd>
        </div>
        <div class="login-fact">
          <dt>权限</dt>
          <dd>控制台与监控平台需要管理员分配角色，注册本身不授予任何管理权限</dd>
        </div>
        <div class="login-fact">
          <dt>密码</dt>
          <dd>服务端以 scrypt 加盐摘要存储，任何接口都不回显密码或哈希</dd>
        </div>
      </dl>
    </section>

    <section class="login-form-col">
      <form class="card login-card" novalidate @submit.prevent="submit">
        <div class="card-head">
          创建账号
          <span class="hint">无需邮箱</span>
        </div>

        <div class="card-body">
          <div class="field-group">
            <label class="field" for="reg-user">用户名</label>
            <input
              id="reg-user"
              v-model="username"
              class="input"
              name="username"
              autocomplete="username"
              spellcheck="false"
              placeholder="字母开头，3–32 位"
              :disabled="loading"
            />
            <div class="field-hint">仅允许字母、数字与 _ . -，不允许空格与中文。</div>
          </div>

          <div class="field-group">
            <label class="field" for="reg-disp">显示名（可选）</label>
            <input
              id="reg-disp"
              v-model="displayName"
              class="input"
              maxlength="40"
              placeholder="界面上展示的名字"
              :disabled="loading"
            />
          </div>

          <div class="field-group">
            <label class="field" for="reg-pass">密码</label>
            <input
              id="reg-pass"
              v-model="password"
              class="input"
              type="password"
              name="password"
              autocomplete="new-password"
              :disabled="loading"
            />
            <div class="field-hint">至少 8 位，不能是单一重复字符。</div>
          </div>

          <div class="field-group">
            <label class="field" for="reg-pass2">确认密码</label>
            <input
              id="reg-pass2"
              v-model="confirm"
              class="input"
              type="password"
              autocomplete="new-password"
              :disabled="loading"
            />
            <div v-if="mismatch" class="field-hint err-text">两次输入的密码不一致</div>
          </div>

          <div v-if="error" class="state-err login-err" role="alert">
            <span class="strong">注册失败</span>
            <span class="login-err-detail">{{ error }}</span>
          </div>

          <div class="row wrap login-actions">
            <button class="btn primary" type="submit" :disabled="loading || mismatch">
              {{ loading ? '正在创建…' : '注册并登录' }}
            </button>
            <router-link class="btn ghost" to="/admin/login">已有账号，去登录</router-link>
          </div>

          <p class="field-hint login-note">
            本站若关闭了自助注册，会提示「未开放自助注册」，此时请联系管理员开号。
          </p>
        </div>
      </form>
    </section>
  </div>
</template>

<style scoped>
/* 与 Login.vue 共用同一套版式；只做本页多出来的两处微调 */
.login-shell {
  min-height: 100vh;
  max-width: 1180px;
  margin: 0 auto;
  display: grid;
  grid-template-columns: minmax(0, 1.2fr) minmax(340px, 0.8fr);
  gap: var(--sp-6);
  align-items: center;
  padding: var(--sp-6) clamp(20px, 5vw, 72px);
  position: relative;
  z-index: 1;
}
.login-intro { min-width: 0; }
.login-brand {
  display: flex;
  align-items: center;
  gap: 12px;
  padding-bottom: var(--sp-3);
  border-bottom: 1px solid var(--line);
}
.login-brand-name {
  font-family: var(--font-display);
  font-size: var(--fs-md);
  font-weight: 600;
  letter-spacing: 0.03em;
}
.login-sub {
  margin-top: 4px;
  font-family: var(--font-mono);
  font-size: var(--fs-2xs);
  letter-spacing: 0.2em;
  color: var(--dim);
  text-transform: uppercase;
}
.login-title {
  font-family: var(--font-display);
  font-size: clamp(26px, 3.2vw, 38px);
  font-weight: 600;
  line-height: 1.42;
  letter-spacing: 0.01em;
  margin: var(--sp-5) 0 var(--sp-3);
}
.login-muted { color: var(--muted); font-size: var(--fs-sm); line-height: 2; max-width: 46ch; }
.login-facts { margin: var(--sp-5) 0 0; border-top: 1px solid var(--line); max-width: 52ch; }
.login-fact {
  display: grid;
  grid-template-columns: 62px minmax(0, 1fr);
  gap: var(--sp-3);
  padding: 11px 0;
  border-bottom: 1px solid var(--line-soft);
}
.login-fact dt {
  font-family: var(--font-mono);
  font-size: var(--fs-2xs);
  letter-spacing: 0.14em;
  color: var(--dim);
  padding-top: 3px;
}
.login-fact dd { margin: 0; font-size: var(--fs-sm); color: var(--muted); line-height: 1.8; }
.login-form-col { min-width: 0; }
.login-card { box-shadow: var(--shadow-2); }
.field-group { margin-bottom: var(--sp-3); }
.field-group .field { margin-bottom: 7px; }
.login-err { flex-direction: column; align-items: flex-start; gap: 2px; margin-bottom: var(--sp-3); }
.login-err-detail { font-size: var(--fs-xs); word-break: break-word; }
.login-actions { margin-top: var(--sp-2); }
.login-actions .btn.primary { flex: 1 1 160px; }
.login-note { margin-top: var(--sp-3); }
@media (max-width: 860px) {
  .login-shell {
    grid-template-columns: 1fr;
    gap: var(--sp-4);
    align-items: start;
    padding: var(--sp-5) 18px var(--sp-6);
  }
  .login-title { margin-top: var(--sp-4); font-size: 26px; }
  .login-facts { display: none; }
  .login-muted { margin-bottom: var(--sp-2); }
}
</style>
