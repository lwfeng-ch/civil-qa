<script setup>
/**
 * 我的账号：显示名 / 改密 / 会话管理。
 *
 * 这是「会话管理」对普通用户的可见面。三个设计决定：
 *   1. **只展示 session_key 不展示 token**：Cookie 是 HttpOnly，前端本来就拿不到，
 *      服务端也只下发摘要前 16 位（见 app/auth/store.py::session_key）。
 *   2. 改密后**保留当前会话、撤销其他全部**，并把撤销条数显示出来——
 *      用户需要看到「别的设备被踢下线了」，否则他不会相信改密有效。
 *   3. 「撤销」是逐条动作，不做「全部下线」按钮：当前会话被自己撤销会立刻掉线，
 *      那是一个很容易误触且无法用界面解释的状态。
 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '../api'
import { useAuth } from '../useAuth'

const router = useRouter()
const auth = useAuth()

const displayName = ref('')
const oldPwd = ref('')
const newPwd = ref('')
const pwdMsg = ref('')
const pwdErr = ref('')
const savingPwd = ref(false)

const nameMsg = ref('')
const nameErr = ref('')
const savingName = ref(false)

const sessions = ref([])
const sessErr = ref('')
const loadingSess = ref(false)

const me = computed(() => auth.user.value || {})

function fmt(ts) {
  if (!ts) return '—'
  const d = new Date(ts * 1000)
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

async function loadSessions() {
  loadingSess.value = true
  sessErr.value = ''
  try {
    const body = await api.auth.sessions()
    sessions.value = body.items || []
  } catch (e) {
    sessErr.value = e.message || '会话列表加载失败'
  } finally {
    loadingSess.value = false
  }
}

async function saveName() {
  if (savingName.value) return
  nameMsg.value = ''
  nameErr.value = ''
  savingName.value = true
  try {
    await api.patchUser(me.value.id, { display_name: displayName.value })
    await auth.load(true)
    nameMsg.value = '已保存'
  } catch (e) {
    nameErr.value = e.message || '保存失败'
  } finally {
    savingName.value = false
  }
}

async function changePwd() {
  if (savingPwd.value) return
  pwdMsg.value = ''
  pwdErr.value = ''
  savingPwd.value = true
  try {
    const r = await api.auth.changePassword(oldPwd.value, newPwd.value)
    pwdMsg.value = `密码已更新，已撤销其他设备上的 ${r.revoked_sessions} 个会话`
    oldPwd.value = ''
    newPwd.value = ''
    await loadSessions()
  } catch (e) {
    pwdErr.value = e.message || '修改失败'
  } finally {
    savingPwd.value = false
  }
}

async function revoke(key) {
  sessErr.value = ''
  try {
    await api.auth.revokeSession(key)
    await loadSessions()
  } catch (e) {
    sessErr.value = e.message || '撤销失败'
  }
}

async function doLogout() {
  await auth.logout()
  router.replace('/admin/login')
}

onMounted(async () => {
  await auth.load()
  displayName.value = me.value.display_name || ''
  await loadSessions()
})
</script>

<template>
  <div class="stack">
    <section class="card">
      <div class="card-head">
        身份
        <span class="hint">当前登录账号的显示信息</span>
      </div>
      <div class="card-body">
        <dl class="kv two">
          <div><dt>用户名</dt><dd class="strong">{{ me.username || '—' }}</dd></div>
          <div><dt>角色</dt><dd><span class="tag accent">{{ me.role || '—' }}</span></dd></div>
          <div><dt>权限点</dt><dd>{{ (me.permissions || []).length }} 项</dd></div>
          <div><dt>用户 ID</dt><dd>{{ me.id }}</dd></div>
        </dl>

        <div class="field-group">
          <label class="field" for="acc-name">显示名</label>
          <div class="row">
            <input id="acc-name" v-model="displayName" class="input" maxlength="40" :disabled="savingName" />
            <button class="btn primary" :disabled="savingName" @click="saveName">
              {{ savingName ? '保存中…' : '保存' }}
            </button>
          </div>
          <div class="field-hint">显示名只影响界面展示与用户列表，不参与权限判定。</div>
        </div>

        <div v-if="nameErr" class="state-err" role="alert">{{ nameErr }}</div>
        <div v-if="nameMsg" class="banner info" role="status">{{ nameMsg }}</div>
      </div>
    </section>

    <section class="card">
      <div class="card-head">
        修改密码
        <span class="hint">成功后会自动撤销其他设备上的会话</span>
      </div>
      <div class="card-body">
        <div class="grid-2">
          <div class="field-group">
            <label class="field" for="acc-old">原密码</label>
            <input id="acc-old" v-model="oldPwd" class="input" type="password"
                   autocomplete="current-password" :disabled="savingPwd" />
          </div>
          <div class="field-group">
            <label class="field" for="acc-new">新密码</label>
            <input id="acc-new" v-model="newPwd" class="input" type="password"
                   autocomplete="new-password" :disabled="savingPwd" />
          </div>
        </div>
        <div class="field-hint">
          至少 8 位、不能是单一重复字符。改密后**当前会话保留**，其他设备需重新登录——
          这正是「改密」在密码泄漏时能起作用的原因。
        </div>

        <div v-if="pwdErr" class="state-err" role="alert">{{ pwdErr }}</div>
        <div v-if="pwdMsg" class="banner info" role="status">{{ pwdMsg }}</div>

        <div class="row">
          <button class="btn primary" :disabled="savingPwd" @click="changePwd">
            {{ savingPwd ? '提交中…' : '修改密码' }}
          </button>
        </div>
      </div>
    </section>

    <section class="card">
      <div class="card-head">
        活动会话
        <span class="hint">同一账号在哪些设备上登录着</span>
      </div>
      <div class="card-body">
        <div v-if="sessErr" class="state-err" role="alert">{{ sessErr }}</div>
        <div v-if="loadingSess" class="skeleton">加载中…</div>
        <div v-else-if="!sessions.length" class="empty sm">没有活动会话</div>
        <div v-else class="table-scroll">
          <table class="table">
            <thead>
              <tr>
                <th>会话</th>
                <th>登录时间</th>
                <th>最后活动</th>
                <th>到期</th>
                <th>IP</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="s in sessions" :key="s.session_key">
                <td>
                  <span class="clip mono">{{ s.session_key }}</span>
                  <span v-if="s.current" class="tag ok">当前</span>
                </td>
                <td>{{ fmt(s.created_at) }}</td>
                <td>{{ fmt(s.last_seen_at) }}</td>
                <td>{{ fmt(s.expires_at) }}</td>
                <td>{{ s.ip || '—' }}</td>
                <td>
                  <button v-if="!s.current" class="btn sm danger" @click="revoke(s.session_key)">
                    撤销
                  </button>
                  <span v-else class="dim xsmall">保持登录</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="field-hint">
          会话标识是令牌摘要的前 16 位，既不能反推令牌、也不能用于登录。撤销后该设备需重新登录。
        </div>
      </div>
      <div class="card-foot">
        <button class="btn ghost" @click="loadSessions">刷新</button>
        <span class="spacer"></span>
        <button class="btn danger" @click="doLogout">退出登录</button>
      </div>
    </section>
  </div>
</template>

<style scoped>
.stack { display: flex; flex-direction: column; gap: var(--sp-4); }
.field-group { margin-top: var(--sp-3); }
.mono { font-family: var(--font-mono); }
</style>
