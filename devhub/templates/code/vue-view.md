# 样板：Vue 3 页面

- 适用：在 `web/src/views/` 下新增管理台或用户端页面。
- 来源：`web/src/views/NotFound.vue`（最小页面）、`web/src/App.vue`（布局与页头）、`web/src/api.js`（统一请求与鉴权跳转）。
- 落位：新建 `web/src/views/<Name>.vue`，在 `web/src/main.js` 懒加载注册路由并写 `meta.perm`；页面权限点必须与后端 `app/auth/rbac.py::MENU_SPEC` 逐字一致。

```vue
<script setup>
/**
 * __PAGE_TITLE__（__ROUTE_PATH__）。
 *
 * 职责：__这个页面回答用户什么问题；不负责什么__。
 * 权限：路由 meta.perm = __PERMISSION_POINT__（与后端 MENU_SPEC 一致）。
 */
import { onMounted, ref } from 'vue'
import { api } from '../api'

const loading = ref(false)
const error = ref('')
const data = ref(null)

async function load() {
  loading.value = true
  error.value = ''
  try {
    data.value = await api.__API_METHOD__()
  } catch (e) {
    // 401/403 由 api.js 统一跳转；这里只显示业务错误，不留白屏。
    error.value = e.message || '加载失败'
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="card">
    <div class="card-head">__PAGE_TITLE__</div>
    <div class="card-body">
      <p v-if="error" class="muted small">{{ error }}</p>
      <p v-else-if="loading" class="muted small">加载中…</p>
      <p v-else class="muted small">空状态也要给一句可执行的说明。</p>
    </div>
  </div>
</template>
```

路由注册片段（`web/src/main.js`）：

```js
const Example = defineAsyncComponent(() => import('./views/Example.vue'))
{
  path: '/admin/example',
  component: Example,
  meta: { title: '示例', sub: '一句话说明', docTitle: '示例', perm: 'admin.example' }
}
```

照抄检查：

- [ ] 所有请求走 `web/src/api.js` 的 `req` / `api`，不在页面里直接 `fetch`。
- [ ] 使用既有样式类（`card` / `muted` / `small` 等）与统一术语层 `TERMS`，不自造平行术语。
- [ ] 页面包含加载态、错误态、空状态；不出现静默白屏。
- [ ] 权限只认 `meta.perm` + `auth.has(...)`；不写死角色名做判断。
