<template>
  <button
    class="ba-v3-btn-icon"
    :class="{ active: ui.activeView === 'search' }"
    title="文档与历史消息检索"
    aria-label="文档与历史消息检索"
    :aria-pressed="ui.activeView === 'search'"
    @click="ui.toggleView('search')"
  >
    <svg class="ba-v3-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <circle cx="11" cy="11" r="8" />
      <line x1="21" y1="21" x2="16.65" y2="16.65" />
    </svg>
  </button>
</template>

<script setup lang="ts">
import { useUiStore } from '@/core/stores/ui'
const ui = useUiStore()
</script>

<style scoped lang="scss">
// 与 Panel.vue 的 .ba-v3-btn-icon 保持一致
.ba-v3-btn-icon {
  background: none;
  border: none;
  // 顶栏功能按钮图标走 header.icon 专项，不随全局按钮组联动
  color: var(--ba-header-icon);
  cursor: pointer;
  padding: 6px;
  border-radius: 8px;
  display: flex;
  align-items: center;
  justify-content: center;
  transition: background 0.2s, color 0.2s;

  &:hover {
    background: var(--ba-header-icon-hover-bg);
    color: var(--ba-header-icon-hover);
  }

  &:focus-visible {
    outline: 2px solid var(--ba-accent-brand, #3b82f6);
    outline-offset: 2px;
  }

  // 视图激活态：图标色与悬浮色一致（用户决策）
  &.active {
    background: var(--ba-header-icon-hover-bg);
    color: var(--ba-header-icon-hover);
  }
}

.ba-v3-icon {
  width: 16px;
  height: 16px;
  fill: none;
  stroke: currentColor;
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
  flex-shrink: 0;
  display: block;
  pointer-events: none;
}
</style>
