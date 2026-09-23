<template>
  <button
    class="ba-v3-btn-icon ba-v3-msg-toggle"
    :class="{ active: ui.activeView === 'messages', 'has-unread': notifications.unreadCount > 0 }"
    :title="ui.activeView === 'messages' ? '关闭消息中心' : '消息中心'"
    :aria-pressed="ui.activeView === 'messages'"
    @click="ui.toggleView('messages')"
  >
    <svg class="ba-v3-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <!-- 铃铛图标 -->
      <path
        d="M14.857 17.082a23.848 23.848 0 0 0 5.454-1.31A8.967 8.967 0 0 1 18 9.75V9A6 6 0 0 0 6 9v.75a8.967 8.967 0 0 1-2.312 6.022c1.733.64 3.56 1.085 5.455 1.31m5.714 0a24.255 24.255 0 0 1-5.714 0m5.714 0a3 3 0 1 1-5.714 0"
      />
    </svg>
    <!-- 未读徽章 -->
    <span v-if="notifications.unreadCount > 0" class="ba-v3-msg-badge" :class="{ critical: notifications.criticalUnreadCount > 0 }">
      {{ badgeText }}
    </span>
  </button>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useUiStore } from '@/core/stores/ui'
import { useNotificationsStore } from '../store'

const ui = useUiStore()
const notifications = useNotificationsStore()

const badgeText = computed(() => {
  const n = notifications.unreadCount
  return n > 99 ? '99+' : String(n)
})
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

.ba-v3-msg-badge {
  position: absolute;
  top: 0;
  right: 0;
  min-width: 16px;
  height: 16px;
  padding: 0 4px;
  background: var(--ba-accent-danger);
  // 红底白字不随主题翻转（饱和红底上白字深/浅主题均可读）
  color: #fff;
  font-size: 10px;
  font-weight: 600;
  line-height: 16px;
  text-align: center;
  border-radius: 8px;
  transform: translate(2px, -2px);
  box-shadow: 0 0 0 2px var(--ba-header-bg, #162030);
  pointer-events: none;
  user-select: none;

  &.critical {
    // 比普通红更深一档（保持 critical 与普通未读的区分）
    background: color-mix(in srgb, var(--ba-accent-danger) 85%, #000);
    animation: ba-v3-msg-pulse 1.5s ease-in-out infinite;
  }
}

@keyframes ba-v3-msg-pulse {
  0%, 100% {
    box-shadow: 0 0 0 2px var(--ba-header-bg, #162030), 0 0 0 0 color-mix(in srgb, var(--ba-accent-danger) 60%, transparent);
  }
  50% {
    box-shadow: 0 0 0 2px var(--ba-header-bg, #162030), 0 0 0 6px transparent;
  }
}
</style>
