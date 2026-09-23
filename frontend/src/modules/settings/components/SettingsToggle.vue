<template>
  <button
    class="ba-v3-btn-icon ba-v3-settings-toggle"
    :class="{ active: ui.activeView === 'settings' }"
    :title="ui.activeView === 'settings' ? '关闭设置' : '设置'"
    :aria-pressed="ui.activeView === 'settings'"
    @click="ui.toggleView('settings')"
  >
    <!-- 齿轮图标（lucide settings） -->
    <svg class="ba-v3-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z" />
      <circle cx="12" cy="12" r="3" />
    </svg>
  </button>
</template>

<script setup lang="ts">
import { useUiStore } from '@/core/stores/ui'

const ui = useUiStore()
</script>

<style scoped lang="scss">
.ba-v3-btn-icon {
  position: relative;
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
