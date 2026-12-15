<script setup>
/**
 * 角色权限：授权矩阵。
 *
 * 为什么用「权限点 × 角色」的矩阵而不是逐角色翻页
 * ------------------------------------------------
 * 授权判断永远是「这个角色该不该有这个点」，横向对比是主要动作。逐角色翻页会让
 * 「auditor 是否比 user 多一项」这类问题需要来回切换才能回答。
 *
 * 矩阵的单元格是**立即保存**的（点击即提交 PATCH），没有「保存」按钮：
 * 一行多列的草稿态容易让人以为勾了就生效，而实际没提交——这是权限页最常见的误用。
 * 代价是每次勾选一次请求，但授权是低频操作，可接受。
 */
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'

const roles = ref([])
const perms = ref([])
const groups = ref([])
const loading = ref(false)
const err = ref('')
const msg = ref('')
const saving = ref('')

const showNew = ref(false)
const newRole = ref({ name: '', label: '', description: '', permissions: [] })
const createErr = ref('')

const byGroup = computed(() => {
  const out = []
  for (const g of groups.value) {
    const items = perms.value.filter(p => p.group_name === g)
    if (items.length) out.push({ name: g, items })
  }
  return out
})

function permOf(name) {
  return roles.value.find(r => r.name === name) || { permissions: [] }
}

function has(roleName, permName) {
  const r = roles.value.find(x => x.name === roleName)
  return !!r && r.permissions.includes(permName)
}

function flash(t) {
  msg.value = t
  setTimeout(() => { if (msg.value === t) msg.value = '' }, 2400)
}

async function load() {
  loading.value = true
  err.value = ''
  try {
    const [rr, pp] = await Promise.all([api.roles(), api.permissions()])
    roles.value = rr.items || []
    perms.value = pp.items || []
    groups.value = pp.groups || []
  } catch (e) {
    err.value = e.message || '加载失败'
  } finally {
    loading.value = false
  }
}

async function toggle(role, perm) {
  if (saving.value) return
  const cur = new Set(permOf(role.name).permissions)
  if (cur.has(perm.name)) cur.delete(perm.name)
  else cur.add(perm.name)
  saving.value = `${role.name}:${perm.name}`
  err.value = ''
  try {
    const body = await api.patchRole(role.name, { permissions: [...cur] })
    const idx = roles.value.findIndex(r => r.name === role.name)
    if (idx >= 0) roles.value[idx] = body.role
    flash(`${role.name} · ${perm.name} 已${cur.has(perm.name) ? '授予' : '回收'}`)
  } catch (e) {
    err.value = e.message || '保存失败'
  } finally {
    saving.value = ''
  }
}

async function createRole() {
  createErr.value = ''
  try {
    await api.createRole({
      name: newRole.value.name,
      label: newRole.value.label,
      description: newRole.value.description,
      permissions: newRole.value.permissions
    })
    showNew.value = false
    const name = newRole.value.name
    newRole.value = { name: '', label: '', description: '', permissions: [] }
    flash(`已创建角色 ${name}`)
    await load()
  } catch (e) {
    createErr.value = e.message || '创建失败'
  }
}

async function removeRole(r) {
  err.value = ''
  try {
    await api.deleteRole(r.name)
    flash(`已删除角色 ${r.name}`)
    await load()
  } catch (e) {
    err.value = e.message || '删除失败'
  }
}

onMounted(load)
</script>

<template>
  <div class="stack">
    <section class="card">
      <div class="card-head">
        角色
        <span class="hint">内置角色可改权限但不可删除；仍在被使用的角色不可删除</span>
      </div>
      <div class="card-body">
        <div v-if="err" class="state-err" role="alert">{{ err }}</div>
        <div v-if="msg" class="banner info" role="status">{{ msg }}</div>
        <div v-if="loading" class="skeleton">加载中…</div>
        <div v-else class="table-scroll">
          <table class="table">
            <thead>
              <tr>
                <th>角色</th>
                <th>名称</th>
                <th>说明</th>
                <th>用户数</th>
                <th>权限点</th>
                <th>类型</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in roles" :key="r.name">
                <td class="strong">{{ r.label }}</td>
                <td><span class="clip mono">{{ r.name }}</span></td>
                <td class="small muted">{{ r.description || '—' }}</td>
                <td>{{ r.user_count }}</td>
                <td>{{ r.permissions.length }}</td>
                <td>
                  <span class="tag" :class="r.builtin ? 'neutral' : 'accent'">
                    {{ r.builtin ? '内置' : '自定义' }}
                  </span>
                </td>
                <td>
                  <button
                    v-if="!r.builtin"
                    class="btn sm danger"
                    :disabled="r.user_count > 0"
                    :title="r.user_count > 0 ? '仍有用户使用该角色，请先调整这些用户' : ''"
                    @click="removeRole(r)"
                  >
                    删除
                  </button>
                  <span v-else class="dim xsmall">不可删除</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <div class="row toolbar">
          <button class="btn primary" @click="showNew = !showNew">
            {{ showNew ? '收起' : '新建角色' }}
          </button>
        </div>

        <div v-if="showNew" class="create-box">
          <div class="grid-2">
            <div class="field-group">
              <label class="field" for="nr-name">角色名</label>
              <input id="nr-name" v-model="newRole.name" class="input" placeholder="小写字母开头，如 paralegal" />
            </div>
            <div class="field-group">
              <label class="field" for="nr-label">显示名</label>
              <input id="nr-label" v-model="newRole.label" class="input" maxlength="40" placeholder="如 法务助理" />
            </div>
          </div>
          <div class="field-group">
            <label class="field" for="nr-desc">说明</label>
            <input id="nr-desc" v-model="newRole.description" class="input" maxlength="200" />
          </div>
          <div v-if="createErr" class="state-err" role="alert">{{ createErr }}</div>
          <div class="row">
            <button class="btn primary" @click="createRole">创建</button>
            <span class="field-hint">新角色默认无任何权限点，创建后在下方矩阵里勾选。</span>
          </div>
        </div>
      </div>
    </section>

    <section class="card">
      <div class="card-head">
        授权矩阵
        <span class="hint">勾选即保存（无草稿态，避免「勾了但没提交」）</span>
      </div>
      <div class="card-body">
        <div class="table-scroll">
          <table class="table matrix">
            <thead>
              <tr>
                <th class="perm-col">权限点</th>
                <th v-for="r in roles" :key="r.name" class="role-col" :title="r.description">
                  {{ r.name }}
                </th>
              </tr>
            </thead>
            <tbody v-for="g in byGroup" :key="g.name">
              <tr class="group-row">
                <td :colspan="roles.length + 1">{{ g.name }}</td>
              </tr>
              <tr v-for="p in g.items" :key="p.name">
                <td class="perm-col">
                  <div class="strong small">{{ p.label }}</div>
                  <div class="dim xsmall mono">{{ p.name }}</div>
                </td>
                <td v-for="r in roles" :key="r.name" class="role-col">
                  <input
                    type="checkbox"
                    :checked="has(r.name, p.name)"
                    :disabled="r.name === 'admin' || saving === `${r.name}:${p.name}`"
                    :title="r.name === 'admin' ? '系统管理员的权限恒为全部权限点，不可编辑' : ''"
                    :aria-label="`${r.name} 的 ${p.name}`"
                    @change="toggle(r, p)"
                  />
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="field-hint">
          权限点的事实源是后端代码（app/auth/rbac.py），本页只反映它。授权变更立即生效，
          无需重启；每次变更都会写入审计（role.update）。
          系统管理员（admin）一列不可编辑：它的权限恒等于全部权限点，新增权限点会自动跟上。
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.stack { display: flex; flex-direction: column; gap: var(--sp-4); }
.toolbar { margin-top: var(--sp-3); gap: var(--sp-2); }
.create-box { border: 1px solid var(--line); border-radius: var(--r-2); padding: var(--sp-3); margin-top: var(--sp-3); }
.field-group { margin-bottom: var(--sp-2); }
.mono { font-family: var(--font-mono); }
.matrix .perm-col { min-width: 220px; }
.matrix .role-col { text-align: center; width: 84px; }
.matrix .group-row td {
  background: var(--bg-2);
  font-size: var(--fs-2xs);
  letter-spacing: 0.12em;
  text-transform: uppercase;
  color: var(--dim);
}
</style>
