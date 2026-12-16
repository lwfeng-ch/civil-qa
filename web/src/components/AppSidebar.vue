<script setup>
/**
 * 侧栏导航。
 *
 * 与上一版相比删掉了三样东西，且都是有意删除：
 *   1. **§01–§12 编号**：12 个序号不携带任何信息，却让界面像一本编号表册；
 *   2. **虚线分组标题 + 楷体英文**：`QUALITY · 问答与质量` 这类双语标题
 *      在中文产品里是噪音，现在只保留中文小标签；
 *   3. **每项左侧的 2px 竖线高亮**：改成药丸底（rounded pill），
 *      这是当前主流后台的选中态写法，滚动时也不会一行里出现两三道竖线。
 *
 * 本轮（2026-12-13）改动只有一处：NAV 从「组件内写死的 12 项」改为
 * **由后端 `/api/auth/me` 下发的 menus**（app/auth/rbac.py::MENU_SPEC 投影）。
 * 理由：菜单必须与权限同源。写死 NAV 时，auditor 角色也能在侧栏看到「用户管理」，
 * 点进去才 403——那种「看得见但用不了」是权限系统最典型的体验缺陷。
 * 这里的 `menus` prop 缺省为空数组，因此「未登录 / 加载中」侧栏是空的，
 * 不会闪出一份假菜单。`/account` 与「问答页」等公共出口单独渲染在页脚。
 */
import { computed } from 'vue'
import { useAuth } from '../useAuth'
import { roleLabel } from '../api'

const props = defineProps({
  health: { type: Object, default: null },
  menus: { type: Array, default: () => [] }
})
const emit = defineEmits(['navigate', 'logout'])

const auth = useAuth()
const groups = computed(() => props.menus || [])
const who = computed(() => auth.user.value || null)
</script>

<template>
  <div class="brand">
    <div class="brand-row">
      <span class="seal" aria-hidden="true">典</span>
      <div>
        <h1>民法典智能问答</h1>
        <div class="sub">CIVIL CODE</div>
      </div>
    </div>
  </div>

  <nav class="nav" aria-label="控制台导航">
    <template v-for="g in groups" :key="g.group">
      <div class="nav-group">{{ g.group }}</div>
      <router-link
        v-for="n in g.items"
        :key="n.path"
        :to="n.path"
        active-class="active"
        @click="emit('navigate')"
      >
        {{ n.label }}
        <span v-if="n.flag" class="nav-flag">{{ n.flag }}</span>
      </router-link>
    </template>
    <div v-if="!groups.length" class="nav-empty">当前账号无控制台权限</div>
  </nav>

  <div class="side-foot">
    <div class="sf-row">
      <span class="live" :class="{ off: health && !health.ok }" aria-hidden="true"></span>
      <span>{{ health ? (health.ok ? '服务运行中' : '服务未连接') : '正在探测…' }}</span>
    </div>
    <div v-if="health && health.articles !== undefined">{{ health.articles }} 条 · {{ health.provider }}</div>
    <div v-if="who" class="sf-who">
      <router-link to="/account" @click="emit('navigate')">
        {{ who.display_name || who.username }}
      </router-link>
      <span class="tag accent">{{ roleLabel(who.role) }}</span>
    </div>
    <div class="sf-actions">
      <router-link to="/" @click="emit('navigate')">问答页</router-link>
      <router-link to="/account" @click="emit('navigate')">我的账号</router-link>
      <a href="#" @click.prevent="emit('logout')">退出</a>
    </div>
  </div>
</template>
