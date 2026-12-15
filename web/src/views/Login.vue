<script setup>
/**
 * 登录页。
 *
 * 版式取向（改造前是「居中一张 320px 小卡 + 12px 圆角 + 实心 accent 按钮」，
 * 那套语汇与全站的发丝线 / 细圆角 / 宋体标题体系无关，看上去像另一个产品）：
 *   1. **两栏而不是居中小卡**：左栏交代这是什么系统、凭什么可信，右栏才是表单。
 *      居中小卡的登录页没有信息层级，也无法在断网答辩时说明系统状态。
 *   2. 复用 `.card` / `.seal` / `.input` / `label.field` / `.btn.primary` / `.state-err`，
 *      一枚印章、一个宋体标题、一条朱砂细线，与侧栏和问答页共用同一套语汇。
 *   3. 副标题用等宽 + 大字距，对齐页头 `§` 眉标的读法。
 *
 * 语义不变：仍然只调 `api.auth.login`，成功后 `replace` 到概览；
 * 「← 返回问答页」的出口保留（未登录用户不该被困在这一页）。
 */
import { ref } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { api } from '../api'
import { useAuth } from '../useAuth'

const router = useRouter()
const route = useRoute()
const auth = useAuth()
const username = ref('admin')
const password = ref('')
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
    const next = typeof route.query.next === 'string' && route.query.next.startsWith('/')
      ? route.query.next
      : '/admin/dashboard'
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
  <div class="login-shell">
    <!-- 左栏：系统是什么、凭什么可信。窄屏时收在表单上方，只保留标题与副标题 -->
    <section class="login-intro">
      <div class="login-brand">
        <span class="seal" aria-hidden="true">典</span>
        <div>
          <div class="login-brand-name">民法典智能问答</div>
          <div class="login-sub">管理控制台 · 需登录</div>
        </div>
      </div>

      <h1 class="login-title">
        模型只负责<span class="accent-text">检索</span>与<span class="accent-text">作答</span>，<br />
        停机与合格与否由代码判定。
      </h1>

      <p class="login-muted">
        本控制台用于查看运行事实：每次作答的决策轨迹、验收判定、引用核验结果与成本。
        对外问答页无需登录，控制台内的参数与密钥需要管理员身份。
      </p>

      <dl class="login-facts">
        <div class="login-fact">
          <dt>语料</dt>
          <dd>《中华人民共和国民法典》7 编 1260 条，条号与正文可逐条核对</dd>
        </div>
        <div class="login-fact">
          <dt>判定</dt>
          <dd>门控、拒答与引用核验均由确定性代码执行，不经模型自评</dd>
        </div>
        <div class="login-fact">
          <dt>凭据</dt>
          <dd>API Key 只写不读，服务端加密存储，任何页面都不回显明文</dd>
        </div>
      </dl>
    </section>

    <!-- 右栏：表单。宽度用 minmax 兜住，窄屏整列落到下方 -->
    <section class="login-form-col">
      <form class="card login-card" novalidate @submit.prevent="submit">
        <div class="card-head">
          登录
          <span class="hint">管理控制台 · 需登录</span>
        </div>

        <div class="card-body">
          <div class="field-group">
            <label class="field" for="login-user">用户名</label>
            <input
              id="login-user"
              v-model="username"
              class="input"
              name="username"
              autocomplete="username"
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
              type="password"
              name="password"
              autocomplete="current-password"
              :disabled="loading"
            />
            <div class="field-hint">连续失败会触发登录限流，错误提示不会说明是哪一项不对。</div>
          </div>

          <!-- 错误态走全站同一件 .state-err：左侧朱砂细线 + 标题即原因 -->
          <div v-if="error" class="state-err login-err" role="alert">
            <span class="strong">登录失败</span>
            <span class="login-err-detail">{{ error }}</span>
          </div>

          <div class="row wrap login-actions">
            <button class="btn primary" type="submit" :disabled="loading">
              {{ loading ? '正在验证…' : '登录控制台' }}
            </button>
            <router-link class="btn ghost" to="/">← 返回问答页</router-link>
          </div>

          <div class="login-alt">
            还没有账号？
            <router-link to="/admin/register">注册一个</router-link>
            <span class="dim">·</span>
            <router-link to="/">匿名问答</router-link>
          </div>

          <p class="field-hint login-note">
            登录态存在 HttpOnly Cookie 中，前端读不到令牌；关闭浏览器即失效。
          </p>
        </div>
      </form>
    </section>
  </div>
</template>

<style scoped>
/* 只做版式，不含任何色值：颜色一律来自 tokens（契约 §0.4、§2） */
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

/* 副标题：等宽 + 大字距，与页头 / 侧栏的 § 眉标同一读法 */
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

.login-muted {
  color: var(--muted);
  font-size: var(--fs-sm);
  line-height: 2;
  max-width: 46ch;
}

/* 三条事实：用发丝线分隔的账本式列表，不做成三张彩色小卡 */
.login-facts {
  margin: var(--sp-5) 0 0;
  border-top: 1px solid var(--line);
  max-width: 52ch;
}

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

.login-fact dd {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--muted);
  line-height: 1.8;
}

.login-form-col { min-width: 0; }
.login-card { box-shadow: var(--shadow-2); }

.field-group { margin-bottom: var(--sp-3); }
.field-group .field { margin-bottom: 7px; }

.login-err {
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  margin-bottom: var(--sp-3);
}
.login-err-detail { font-size: var(--fs-xs); word-break: break-word; }

.login-actions { margin-top: var(--sp-2); }
.login-actions .btn.primary { flex: 1 1 160px; }

.login-note { margin-top: var(--sp-3); }

.login-alt {
  margin-top: var(--sp-3);
  padding-top: var(--sp-3);
  border-top: 1px solid var(--line-soft);
  font-size: var(--fs-sm);
  color: var(--muted);
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

/* ≥860px 才两栏；更窄时左栏只留品牌与标题，表单紧跟其后，避免「小卡居中」 */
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
