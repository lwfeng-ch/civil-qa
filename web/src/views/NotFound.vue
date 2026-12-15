<script setup>
/**
 * 404：改造前所有未匹配路径都 redirect 到 '/'，用户输错地址会被「静默送回首页」，
 * 既看不出自己错了，也没法从错地址里恢复。这里给一个说明 + 两个出口。
 */
import { computed } from 'vue'
import { useRoute } from 'vue-router'

const route = useRoute()
const bad = computed(() => route.fullPath)
</script>

<template>
  <div class="card">
    <div class="card-head">地址未匹配</div>
    <div class="card-body">
      <p class="muted small">没有找到对应页面：<span class="mono">{{ bad }}</span></p>
      <p class="small dim" style="margin-top: 8px; line-height: 1.9">
        控制台的页面都挂在 <span class="mono">/admin/*</span> 与 <span class="mono">/obs/*</span> 下；
        问答页在 <span class="mono">/</span>。
      </p>
      <div class="row wrap" style="margin-top: 18px">
        <router-link class="btn sm primary" to="/">去问答页</router-link>
        <router-link class="btn sm" to="/admin/dashboard">回控制台概览</router-link>
      </div>
    </div>
  </div>
</template>
