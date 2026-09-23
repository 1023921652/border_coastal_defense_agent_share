<script setup lang="ts">
// 布局壳：仅承载主页视图；助手 SDK 渲染在 main.ts 创建的 body 直系
// #assistant-root 容器中（与 Vue 应用树解耦，SDK destroy 不牵连主页）
import Home from '@/views/Home.vue'
</script>

<template>
  <div class="bcd-app">
    <Home />
  </div>
</template>
