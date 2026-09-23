<template>
  <button
    class="ba-v3-btn-icon"
    :class="{ active: ui.activeView === 'workspace' }"
    :title="ui.activeView === 'workspace' ? '关闭用户空间' : '用户空间'"
    :aria-pressed="ui.activeView === 'workspace'"
    @click="ui.toggleView('workspace')"
  >
    <svg class="ba-v3-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <path
        d="M13.5 16.875h3.375m0 0h3.375m-3.375 0V13.5m0 3.375v3.375M6 10.5h2.25a2.25 2.25 0 0 0 2.25-2.25V6a2.25 2.25 0 0 0-2.25-2.25H6A2.25 2.25 0 0 0 3.75 6v2.25A2.25 2.25 0 0 0 6 10.5Zm0 9.75h2.25A2.25 2.25 0 0 0 10.5 18v-2.25a2.25 2.25 0 0 0-2.25-2.25H6a2.25 2.25 0 0 0-2.25 2.25V18A2.25 2.25 0 0 0 6 20.25Zm9.75-9.75H18a2.25 2.25 0 0 0 2.25-2.25V6A2.25 2.25 0 0 0 18 3.75h-2.25A2.25 2.25 0 0 0 13.5 6v2.25a2.25 2.25 0 0 0 2.25 2.25Z"
      />
    </svg>
  </button>
</template>

<script setup lang="ts">
import { useUiStore } from '@/core/stores/ui'
const ui = useUiStore()
</script>

<style scoped lang="scss">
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
