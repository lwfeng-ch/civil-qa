<script setup>
/**
 * 用户管理（基础数据管理）。
 *
 * 三条与后端硬约束对应的界面规则，缺一条就会让人「点了才发现不行」：
 *   1. **没有删除按钮**。后端不提供物理删除（审计日志按 `u:<id>` 记录，
 *      删掉用户后历史记录就指向不存在的对象）。下线一律「禁用」。
 *   2. 修改自己的角色 / 禁用自己的账号 → 后端 409，前端在行内直接禁用这两个操作，
 *      并在提示里说明原因，而不是让人点了报错。
 *   3. 角色下拉的选项来自 `/api/roles`（含自定义角色），不写死 admin/auditor/user。
 */
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import { useAuth } from '../useAuth'

const auth = useAuth()
const me = computed(() => auth.user.value || {})

const items = ref([])
const total = ref(0)
const page = ref(1)
const size = ref(20)
const q = ref('')
const roleFilter = ref('')
const disabledFilter = ref('')
const loading = ref(false)
const err = ref('')
const msg = ref('')

const roles = ref([])
const roleError = ref(false)

const showCreate = ref(false)
const form = ref({ username: '', password: '', role: 'user', display_name: '' })
const createErr = ref('')
const creating = ref(false)

const resetTarget = ref(null)
const resetPwd = ref('')
const resetErr = ref('')
const resetting = ref(false)

function fmt(ts) {
  if (!ts) return '—'
  const d = new Date(ts * 1000)
  const p = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

async function loadRoles() {
  if (!auth.has('admin.roles')) return
  roleError.value = false
  try {
    const body = await api.roles()
    roles.value = body.items || []
  } catch (e) {
    // 角色列表拿不到不影响用户列表渲染，只是下拉会退化成纯文本
    roles.value = []
    roleError.value = true
  }
}

async function load() {
  loading.value = true
  err.value = ''
  try {
    const body = await api.users({
      q: q.value,
      role: roleFilter.value,
      disabled: disabledFilter.value,
      page: page.value,
      size: size.value
    })
    items.value = body.items || []
    total.value = body.total || 0
  } catch (e) {
    err.value = e.message || '加载失败'
  } finally {
    loading.value = false
  }
}

function flash(text) {
  msg.value = text
  setTimeout(() => { if (msg.value === text) msg.value = '' }, 2600)
}

async function submitCreate() {
  if (creating.value) return
  createErr.value = ''
  creating.value = true
  try {
    await api.createUser({ ...form.value })
    showCreate.value = false
    const name = form.value.username
    form.value = { username: '', password: '', role: 'user', display_name: '' }
    flash(`已创建用户 ${name}`)
    await load()
  } catch (e) {
    createErr.value = e.message || '创建失败'
  } finally {
    creating.value = false
  }
}

async function toggleDisabled(u) {
  err.value = ''
  try {
    await api.patchUser(u.id, { disabled: !u.disabled })
    flash(`${u.username} 已${u.disabled ? '启用' : '禁用'}`)
    await load()
  } catch (e) {
    err.value = e.message || '操作失败'
  }
}

async function changeRole(u, value) {
  err.value = ''
  if (value === u.role) return
  try {
    await api.patchUser(u.id, { role: value })
    flash(`${u.username} 的角色已改为 ${value}`)
    await load()
  } catch (e) {
    err.value = e.message || '操作失败'
    await load()
  }
}

function openReset(u) {
  resetTarget.value = u
  resetPwd.value = ''
  resetErr.value = ''
}

async function submitReset() {
  if (resetting.value) return
  resetErr.value = ''
  resetting.value = true
  try {
    const r = await api.resetUserPassword(resetTarget.value.id, resetPwd.value)
    flash(`已重置 ${resetTarget.value.username} 的密码，撤销 ${r.revoked_sessions} 个会话`)
    resetTarget.value = null
  } catch (e) {
    resetErr.value = e.message || '重置失败'
  } finally {
    resetting.value = false
  }
}

function isSelf(u) {
  return u.id === me.value.id
}

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / size.value)))

function go(p) {
  if (p < 1 || p > totalPages.value) return
  page.value = p
  load()
}

onMounted(async () => {
  await Promise.all([loadRoles(), load()])
})
</script>

<template>
  <div class="stack">
    <section class="card tight">
      <div class="card-head">
        用户
        <span class="hint">共 {{ total }} 个账号</span>
      </div>
      <div class="card-body">
        <div class="row wrap toolbar">
          <div class="search-field">
            <label for="users-query" class="field">搜索账号</label>
            <input id="users-query" v-model="q" class="input" placeholder="搜索用户名或显示名" @keyup.enter="page = 1; load()" />
          </div>
          <select v-if="roles.length" v-model="roleFilter" class="select" aria-label="筛选角色" @change="page = 1; load()">
            <option value="">全部角色</option>
            <option v-for="r in roles" :key="r.name" :value="r.name">{{ r.label }}（{{ r.name }}）</option>
          </select>
          <select v-model="disabledFilter" class="select" aria-label="筛选账号状态" @change="page = 1; load()">
            <option value="">全部状态</option>
            <option value="false">启用中</option>
            <option value="true">已禁用</option>
          </select>
          <button class="btn" @click="page = 1; load()">查询</button>
          <button v-if="roles.length" class="btn primary" :aria-expanded="showCreate" @click="showCreate = !showCreate">
            {{ showCreate ? '收起' : '新建用户' }}
          </button>
          <span v-if="roleError" role="status" class="small">角色列表暂时不可用。
            <button class="btn sm" type="button" @click="loadRoles">重试</button>
          </span>
        </div>

        <div v-if="showCreate" class="create-box">
          <div class="grid grid-2">
            <div class="field-group">
              <label class="field" for="nu-name">用户名</label>
              <input id="nu-name" v-model="form.username" class="input" placeholder="字母开头，3–32 位" />
            </div>
            <div class="field-group">
              <label class="field" for="nu-disp">显示名</label>
              <input id="nu-disp" v-model="form.display_name" class="input" maxlength="40" placeholder="可留空" />
            </div>
            <div class="field-group">
              <label class="field" for="nu-pwd">初始密码</label>
              <input id="nu-pwd" v-model="form.password" class="input" type="password" autocomplete="new-password" />
            </div>
            <div class="field-group">
              <label class="field" for="nu-role">角色</label>
              <select id="nu-role" v-model="form.role" class="select">
                <option v-for="r in roles" :key="r.name" :value="r.name">{{ r.label }}（{{ r.name }}）</option>
              </select>
            </div>
          </div>
          <div v-if="createErr" class="state-err" role="alert">{{ createErr }}</div>
          <div class="row">
            <button class="btn primary" :disabled="creating" @click="submitCreate">
              {{ creating ? '创建中…' : '创建' }}
            </button>
          </div>
        </div>

        <div v-if="err" class="state-err" role="alert">{{ err }}</div>
        <div v-if="msg" class="banner info" role="status">{{ msg }}</div>
        <div v-if="loading" class="skeleton">加载中…</div>
        <div v-else-if="!items.length" class="empty sm">没有匹配的用户</div>
        <div v-else class="table-scroll">
          <table class="table">
            <thead>
              <tr>
                <th>ID</th>
                <th>用户名</th>
                <th>显示名</th>
                <th>角色</th>
                <th>状态</th>
                <th>创建</th>
                <th>最后登录</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="u in items" :key="u.id" :class="{ 'row-off': u.disabled }">
                <td class="dim">{{ u.id }}</td>
                <td>
                  <span class="strong">{{ u.username }}</span>
                  <span v-if="isSelf(u)" class="tag info">我</span>
                </td>
                <td>{{ u.display_name || '—' }}</td>
                <td>
                  <span v-if="!roles.some(r => r.name === u.role)">{{ u.role }}</span>
                  <select v-else class="select sm"
                    :value="u.role"
                    :aria-label="`${u.username} 的角色`"
                    :disabled="isSelf(u)"
                    :title="isSelf(u) ? '不能修改自己的角色（会失去管理权限）' : ''"
                    @change="changeRole(u, $event.target.value)"
                  >
                    <option v-for="r in roles" :key="r.name" :value="r.name">{{ r.name }}</option>
                  </select>
                </td>
                <td>
                  <span class="tag" :class="u.disabled ? 'bad' : 'ok'">{{ u.disabled ? '已禁用' : '启用中' }}</span>
                </td>
                <td class="dim xsmall">{{ fmt(u.created_at) }}</td>
                <td class="dim xsmall">{{ fmt(u.last_login_at) }}</td>
                <td>
                  <div class="row tight">
                    <button class="btn sm ghost" @click="openReset(u)">重置密码</button>
                    <button
                      class="btn sm"
                      :class="u.disabled ? 'ok' : 'danger'"
                      :disabled="isSelf(u) && !u.disabled"
                      :title="isSelf(u) && !u.disabled ? '不能禁用自己的账号' : ''"
                      @click="toggleDisabled(u)"
                    >
                      {{ u.disabled ? '启用' : '禁用' }}
                    </button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
      <div class="card-foot">
        <div class="pager">
          <button class="btn sm ghost" :disabled="page <= 1" @click="go(page - 1)">上一页</button>
          <span class="dim small">{{ page }} / {{ totalPages }}</span>
          <button class="btn sm ghost" :disabled="page >= totalPages" @click="go(page + 1)">下一页</button>
        </div>
      </div>
    </section>

    <!-- 重置密码用行内弹层而非新页面：它是一次性动作，跳页会丢掉列表筛选条件 -->
    <div v-if="resetTarget" class="drawer-mask" @click="resetTarget = null"></div>
    <aside v-if="resetTarget" class="drawer" role="dialog" aria-modal="true" aria-label="重置密码">
      <div class="card-head">重置 {{ resetTarget.username }} 的密码</div>
      <div class="card-body">
        <div class="field-group">
          <label class="field" for="rp-pwd">新密码</label>
          <input id="rp-pwd" v-model="resetPwd" class="input" type="password" autocomplete="new-password" />
          <div class="field-hint">重置会同时撤销该用户的<strong>全部</strong>会话，用户需用新密码重新登录。</div>
        </div>
        <div v-if="resetErr" class="state-err" role="alert">{{ resetErr }}</div>
        <div class="row">
          <button class="btn primary" :disabled="resetting" @click="submitReset">
            {{ resetting ? '提交中…' : '确认重置' }}
          </button>
          <button class="btn ghost" @click="resetTarget = null">取消</button>
        </div>
      </div>
    </aside>
  </div>
</template>

<style scoped>
.stack { display: flex; flex-direction: column; gap: var(--sp-4); }
.toolbar { gap: var(--sp-2); align-items: flex-end; margin-bottom: var(--sp-4); }
.toolbar .search-field { flex: 2 1 200px; min-width: 0; }
.toolbar .select { flex: 1 1 130px; width: auto; max-width: 100%; }
@media (max-width: 720px) {
  .toolbar .search-field { flex-basis: 100%; }
  .toolbar .select { width: 100%; flex-basis: 46%; }
  .toolbar .btn { flex: 1; min-height: 44px; }
}
.create-box { border: 1px solid var(--line); border-radius: var(--radius); padding: var(--sp-3); margin: var(--sp-3) 0; }
.field-group { margin-bottom: var(--sp-2); }
.row.tight { gap: 6px; flex-wrap: nowrap; }
.select.sm { padding: 2px 6px; font-size: var(--fs-2xs); }
.row-off { opacity: 0.6; }
</style>
