<script setup>
/**
 * 无权限页。
 *
 * 为什么要专门一页而不是静默跳回概览：
 * 角色化之后「看不到某个页面」是常态，静默重定向会让人以为链接坏了。
 * 这里明确说出「缺哪个权限点」，并给出**当前角色实际可去**的入口。
 */
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import { useAuth } from '../useAuth'

const route = useRoute()
const auth = useAuth()

const need = computed(() => route.query.need || '')
const from = computed(() => route.query.from || '')

const firstMenu = computed(() => {
  const menus = auth.menus.value || []
  for (const g of menus) {
    if (g.items && g.items.length) return g.items[0]
  }
  return null
})

const menus = computed(() => auth.menus.value || [])
</script>

<template>
  <div class="deny-shell">
    <section class="card deny-card">
      <div class="card-head">无权限访问</div>
      <div class="card-body">
        <p class="deny-lead">
          当前账号（<span class="strong">{{ auth.user.value?.username || '未登录' }}</span>，
          角色 <span class="tag accent">{{ auth.user.value?.role || '—' }}</span>）
          没有访问该页面所需的权限。
        </p>

        <dl class="kv">
          <div v-if="need"><dt>缺少权限点</dt><dd><code>{{ need }}</code></dd></div>
          <div v-if="from"><dt>目标路径</dt><dd><code>{{ from }}</code></dd></div>
        </dl>

        <div class="field-hint">
          权限由管理员在「角色权限」页分配，分配后立即生效，无需重新登录。
        </div>

        <div class="row wrap">
          <router-link v-if="firstMenu" class="btn primary" :to="firstMenu.path">
            去{{ firstMenu.label }}
          </router-link>
          <router-link class="btn" to="/">返回问答页</router-link>
          <router-link class="btn ghost" to="/account">我的账号</router-link>
        </div>

        <div v-if="menus.length" class="deny-menus">
          <div class="field">你当前可以进入</div>
          <template v-for="g in menus" :key="g.group">
            <div class="deny-group">{{ g.group }}</div>
            <div class="row wrap">
              <router-link v-for="i in g.items" :key="i.path" class="btn sm ghost" :to="i.path">
                {{ i.label }}
              </router-link>
            </div>
          </template>
        </div>
        <div v-else class="empty sm">当前账号没有任何控制台权限点，请联系管理员分配角色。</div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.deny-shell {
  min-height: 100vh;
  display: grid;
  place-items: center;
  padding: var(--sp-6) 18px;
}
.deny-card { max-width: 640px; width: 100%; box-shadow: var(--shadow-2); }
.deny-lead { margin: 0 0 var(--sp-3); line-height: 1.9; }
.deny-menus { margin-top: var(--sp-4); border-top: 1px solid var(--line); padding-top: var(--sp-3); }
.deny-group {
  font-family: var(--font-mono);
  font-size: var(--fs-2xs);
  letter-spacing: 0.14em;
  color: var(--dim);
  margin: var(--sp-2) 0 6px;
}
.field { font-size: var(--fs-2xs); letter-spacing: 0.14em; color: var(--dim); margin-bottom: 6px; }
</style>
