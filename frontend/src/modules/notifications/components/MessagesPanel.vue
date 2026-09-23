<template>
  <div class="ba-v3-messages-panel">
    <!-- 顶部工具栏（与 WorkspacePanel 同款） -->
    <div class="ba-v3-workspace-toolbar">
      <div class="ba-v3-workspace-toolbar-title">
        <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2">
          <path
            d="M14.857 17.082a23.848 23.848 0 0 0 5.454-1.31A8.967 8.967 0 0 1 18 9.75V9A6 6 0 0 0 6 9v.75a8.967 8.967 0 0 1-2.312 6.022c1.733.64 3.56 1.085 5.455 1.31m5.714 0a24.255 24.255 0 0 1-5.714 0m5.714 0a3 3 0 1 1-5.714 0"
          />
        </svg>
        <span>消息中心</span>
        <span v-if="notifications.connected" class="ba-v3-msg-conn online" title="实时连接已建立">●</span>
        <span v-else class="ba-v3-msg-conn offline" title="实时连接断开，已启用 30s 轮询兜底">●</span>
      </div>
      <button
        class="ba-v3-workspace-close"
        title="关闭（Esc）"
        aria-label="关闭"
        @click="ui.setView('chat')"
      >
        <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
          <line x1="18" y1="6" x2="6" y2="18" />
          <line x1="6" y1="6" x2="18" y2="18" />
        </svg>
      </button>
    </div>

    <!-- 筛选 + 操作 -->
    <div class="ba-v3-msgs-tabs">
      <button :class="{ active: filter === 'all' }" @click="filter = 'all'">全部</button>
      <button :class="{ active: filter === 'unread' }" @click="filter = 'unread'">
        未读 <span v-if="notifications.unreadCount" class="ba-v3-msg-count">{{ notifications.unreadCount }}</span>
      </button>
      <button :class="{ active: filter === 'critical' }" @click="filter = 'critical'">
        严重 <span v-if="notifications.criticalUnreadCount" class="ba-v3-msg-count critical">{{ notifications.criticalUnreadCount }}</span>
      </button>
      <button :class="{ active: filter === 'ops' }" @click="filter = 'ops'">
        运维 <span v-if="notifications.opsUnreadCount" class="ba-v3-msg-count">{{ notifications.opsUnreadCount }}</span>
      </button>
      <button
        v-if="filter !== 'ops'"
        class="ba-v3-msgs-markall"
        :disabled="notifications.unreadCount === 0"
        title="仅清除普通消息（info / success）；严重消息需手动点 X 删除"
        @click="onMarkAllRead"
      >
        全部已读
      </button>
    </div>

    <!-- 列表（tabindex 容器聚焦后方向键漫游；item 已有 alert/status 语义，
         不覆盖成 option——roving 高亮纯视觉，同 ChatView 消息列表取舍） -->
    <div
      ref="listRef"
      class="ba-v3-msgs-list"
      tabindex="0"
      aria-label="通知列表：焦点移入后可用上下方向键浏览，Enter 标记已读，Delete 删除"
      @keydown="onListKeydown"
    >
      <div v-if="!filteredItems.length && !notifications.refreshError" class="ba-v3-ws-empty">
        {{ filter === 'unread' ? '暂无未读消息' : filter === 'critical' ? '暂无严重消息' : filter === 'ops' ? '暂无运维消息' : '暂无消息' }}
      </div>
      <div v-else-if="notifications.refreshError" class="ba-v3-ws-empty">
        加载失败：{{ notifications.refreshError }}
        <button class="ba-v3-msgs-retry" @click="notifications.refresh()">重试</button>
      </div>

      <article
        v-for="(n, i) in filteredItems"
        :id="`ba-v3-ntf-${i}`"
        :key="n.id"
        class="ba-v3-msg-item"
        :class="[
          `sev-${n.severity}`,
          {
            'is-latest': n.id === notifications.latestId,
            'is-unread': n.status === 'unread',
            'is-roving-active': i === roving.activeIndex.value,
          },
        ]"
        :role="n.severity === 'critical' && n.status === 'unread' ? 'alert' : 'status'"
      >
        <div class="ba-v3-msg-icon">
          <svg v-if="n.severity === 'success'" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M9 12l2 2 4-4M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z" />
          </svg>
          <svg v-else-if="n.severity === 'info'" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z" />
          </svg>
          <svg v-else-if="n.severity === 'warning'" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M12 9v3m0 3h.01M5.07 19h13.86c1.54 0 2.5-1.67 1.73-3L13.73 4a2 2 0 0 0-3.46 0L3.34 16c-.77 1.33.19 3 1.73 3z" />
          </svg>
          <svg v-else viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M12 9v3m0 3h.01M5.07 19h13.86c1.54 0 2.5-1.67 1.73-3L13.73 4a2 2 0 0 0-3.46 0L3.34 16c-.77 1.33.19 3 1.73 3z" />
          </svg>
        </div>
        <div class="ba-v3-msg-body">
          <div class="ba-v3-msg-title">{{ n.title }}</div>
          <div v-if="n.body" class="ba-v3-msg-text">{{ n.body }}</div>
          <div class="ba-v3-msg-meta">
            <span class="ba-v3-msg-code" :title="n.code">{{ codeToLabel(n.code) }}</span>
            <span class="ba-v3-msg-time">{{ formatTime(n.created_at) }}</span>
          </div>
        </div>
        <div class="ba-v3-msg-actions">
          <button
            v-if="n.status === 'unread'"
            class="ba-v3-msg-mark"
            title="标记已读"
            @click="notifications.markRead(n.id)"
          >已读</button>
          <button
            class="ba-v3-msg-delete"
            title="删除（不可恢复）"
            aria-label="删除"
            @click="onDelete(n.id)"
          >
            <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
              <line x1="18" y1="6" x2="6" y2="18" />
              <line x1="6" y1="6" x2="18" y2="18" />
            </svg>
          </button>
        </div>
      </article>

      <!-- 加载更多（仅用户列表分页；运维列表 refresh 双拉 50 条上限，不分页） -->
      <button
        v-if="filter !== 'ops' && notifications.hasMore && filteredItems.length >= MIN_FOR_MORE"
        class="ba-v3-msgs-more"
        :disabled="notifications.loadingMore"
        @click="notifications.loadMore()"
      >
        {{ notifications.loadingMore ? '加载中...' : '加载更多' }}
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useUiStore } from '@/core/stores/ui'
import { codeToLabel } from '../codeLabels'
import { useNotificationsStore } from '../store'
import { useRovingList } from '@/core/keyboard'
import type { NotificationItem } from '../types'

const ui = useUiStore()
const notifications = useNotificationsStore()
const MIN_FOR_MORE = 20

// 每次打开消息中心全量双拉（用户 50 + ops 50）：兜底 SSE 丢推的 ops 消息
//（refreshIncremental 刻意只补用户消息，运维消息无增量通道；refresh 重建
// _seenIds 与 SSE 推送去重共存，幂等）
onMounted(() => { void notifications.refresh() })

type FilterType = 'all' | 'unread' | 'critical' | 'ops'
const filter = ref<FilterType>('all')

// 四 tab 隔离矩阵：ops tab 专查运维列表；用户三 tab 防御性排除 ops
//（items 由后端默认排除，理论上不含——双保险防旧数据混入）
const filteredItems = computed<NotificationItem[]>(() => {
  if (filter.value === 'ops') return notifications.sortedOpsItems
  const list = notifications.sortedItems.filter((n) => n.category !== 'ops')
  if (filter.value === 'unread') return list.filter((n) => n.status === 'unread')
  if (filter.value === 'critical') return list.filter((n) => n.severity === 'critical')
  return list
})

// ===== 键盘漫游 =====
// ↑/↓/Home/End 移动高亮 + scrollIntoView 跟随；Enter/Space 标记已读（已读则 no-op）；
// Delete 删除当前项。列表实时增删（SSE 推送）由 roving 内置 count clamp 收回越界索引
const listRef = ref<HTMLElement | null>(null)
const roving = useRovingList({
  count: () => filteredItems.value.length,
  onActivate: (i) => {
    const item = filteredItems.value[i]
    if (item && item.status === 'unread') void notifications.markRead(item.id)
  },
  onMove: (i) => {
    listRef.value
      ?.querySelector(`#ba-v3-ntf-${i}`)
      ?.scrollIntoView({ block: 'nearest' })
  },
})

// 筛选切换后列表内容全变：重置回未漫游态
watch(filter, () => roving.reset())

function onListKeydown(e: KeyboardEvent) {
  if (roving.handleKeydown(e)) {
    e.preventDefault()
    return
  }
  if (e.key === 'Delete') {
    const item = filteredItems.value[roving.activeIndex.value]
    if (item) {
      e.preventDefault()
      void onDelete(item.id)
    }
  }
}

function formatTime(iso: string): string {
  try {
    const d = new Date(iso)
    const now = new Date()
    const diff = now.getTime() - d.getTime()
    if (diff < 60_000) return '刚刚'
    if (diff < 3_600_000) return `${Math.floor(diff / 60_000)} 分钟前`
    if (diff < 86_400_000) return `${Math.floor(diff / 3_600_000)} 小时前`
    if (diff < 7 * 86_400_000) return `${Math.floor(diff / 86_400_000)} 天前`
    return d.toLocaleString('zh-CN', { hour12: false })
  } catch {
    return iso
  }
}

async function onMarkAllRead() {
  await notifications.markAllRead()
}

async function onDelete(id: number) {
  await notifications.deleteOne(id)
}
</script>

<style scoped lang="scss">
.ba-v3-messages-panel {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
}

.ba-v3-workspace-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 16px;
  border-bottom: 1px solid var(--ba-card-border);
}

.ba-v3-workspace-toolbar-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  color: var(--ba-card-text);
  font-weight: 500;
}

.ba-v3-msg-conn {
  font-size: 10px;
  margin-left: 4px;
  &.online { color: var(--ba-status-success); }
  &.offline { color: var(--ba-status-warning); }
}

.ba-v3-workspace-close {
  flex-shrink: 0;
  width: 28px;
  height: 28px;
  padding: 0;
  background: transparent;
  border: none;
  border-radius: 6px;
  // 静止态归浅朴素级；hover 保持 danger 语义色
  color: var(--ba-button-plain-light-text, var(--ba-card-muted));
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: background 0.15s, color 0.15s;

  svg {
    width: 14px;
    height: 14px;
    fill: none;
    stroke: currentColor;
    stroke-width: 2;
    stroke-linecap: round;
    stroke-linejoin: round;
  }

  &:hover {
    background: var(--ba-danger-dim);
    color: var(--ba-accent-danger);
  }

  &:focus-visible {
    outline: 2px solid var(--ba-accent-brand, #3b82f6);
    outline-offset: 2px;
  }
}

.ba-v3-msgs-tabs {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 8px 12px;
  border-bottom: 1px solid var(--ba-card-border);

  button {
    // 筛选 tab 归浅朴素级：透明底文字钮，hover 才显底；active 为选中态保持 plain 组
    background: transparent;
    border: 1px solid transparent;
    color: var(--ba-button-plain-light-text, var(--ba-card-muted));
    padding: 4px 10px;
    border-radius: 4px;
    font-size: 12px;
    cursor: pointer;
    transition: all 0.15s;

    &:hover {
      background: var(--ba-button-plain-light-bg-hover, var(--ba-card-hover-bg));
      color: var(--ba-button-plain-light-text-hover, var(--ba-card-text));
    }

    &.active {
      background: var(--ba-card-tag-bg);
      color: var(--ba-button-plain-text-hover, #ffffff);
      border-color: var(--ba-button-plain-border, transparent);
    }

    &:disabled {
      opacity: 0.4;
      cursor: not-allowed;
    }
  }

  .ba-v3-msgs-markall {
    // 「全部已读」归浅朴素级：无描边文字钮，hover 才显底
    margin-left: auto;
    color: var(--ba-button-plain-light-text, var(--ba-card-text));
    &:hover:not(:disabled) {
      background: var(--ba-button-plain-light-bg-hover, var(--ba-card-hover-bg));
    }
  }
}

.ba-v3-msg-count {
  display: inline-block;
  min-width: 16px;
  padding: 0 4px;
  height: 14px;
  line-height: 14px;
  background: var(--ba-danger-dim);
  color: var(--ba-accent-danger);
  border-radius: 7px;
  font-size: 10px;
  font-weight: 600;
  margin-left: 4px;

  &.critical {
    background: var(--ba-accent-danger);
    // danger 实底上固定白字：红底白字在深/浅主题下均保证对比度，不随主题翻转
    color: #fff;
  }
}

.ba-v3-msgs-list {
  flex: 1;
  overflow-y: auto;
  padding: 8px 12px 16px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.ba-v3-ws-empty {
  text-align: center;
  color: var(--ba-card-muted);
  font-size: 13px;
  padding: 40px 20px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
}

.ba-v3-msgs-retry {
  background: transparent;
  border: 1px solid var(--ba-button-plain-border, var(--ba-card-border));
  color: var(--ba-button-plain-text, var(--ba-card-text));
  padding: 4px 12px;
  border-radius: 4px;
  cursor: pointer;
  font-size: 12px;

  &:hover {
    background: var(--ba-button-plain-bg-hover, var(--ba-card-hover-bg));
  }
}

.ba-v3-msg-item {
  display: flex;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 6px;
  background: var(--ba-card-bg);
  border-left: 3px solid transparent;
  transition: background 0.2s, color 0.2s;
  position: relative;

  // severity 边框色（v2：warning=橙 / error=红 / critical=红+脉冲）
  &.sev-success { border-left-color: var(--ba-status-success); }
  &.sev-info { border-left-color: var(--ba-status-info); }
  &.sev-warning { border-left-color: var(--ba-status-warning); }
  &.sev-error { border-left-color: var(--ba-accent-danger); }
  &.sev-critical {
    border-left-color: var(--ba-accent-danger);
    border-left-width: 4px;
    animation: ba-v3-msg-critical-pulse 2s ease-in-out infinite;
  }

  &.is-unread {
    background: var(--ba-brand-dim);
  }

  &.is-latest {
    box-shadow: 0 0 0 1px var(--ba-accent-brand, #3b82f6);
    animation: ba-v3-msg-highlight 3s ease-out;
  }

  &:hover {
    background: var(--ba-card-hover-bg);
  }

  // 键盘漫游高亮（同 hover 视觉）
  &.is-roving-active {
    background: var(--ba-card-hover-bg);
  }
}

@keyframes ba-v3-msg-critical-pulse {
  // 全透明 rgba(...,0) 为扩散光晕插值起点，不可见，保留字面量
  0%, 100% { box-shadow: inset 3px 0 0 var(--ba-accent-danger), 0 0 0 0 rgba(239, 68, 68, 0); }
  50% { box-shadow: inset 3px 0 0 var(--ba-accent-danger), 0 0 0 3px var(--ba-danger-dim); }
}

@media (prefers-reduced-motion: reduce) {
  .ba-v3-msg-item.sev-critical {
    animation: none;
  }
}

@keyframes ba-v3-msg-highlight {
  0% { background: var(--ba-brand-glow); }
  100% { background: var(--ba-brand-dim); }
}

.ba-v3-msg-icon {
  flex-shrink: 0;
  width: 20px;
  height: 20px;
  display: flex;
  align-items: center;
  justify-content: center;
}

.ba-v3-msg-item.sev-success .ba-v3-msg-icon { color: var(--ba-status-success); }
.ba-v3-msg-item.sev-info .ba-v3-msg-icon { color: var(--ba-status-info); }
.ba-v3-msg-item.sev-warning .ba-v3-msg-icon { color: var(--ba-status-warning); }
.ba-v3-msg-item.sev-error .ba-v3-msg-icon { color: var(--ba-accent-danger); }
.ba-v3-msg-item.sev-critical .ba-v3-msg-icon { color: var(--ba-accent-danger); }

.ba-v3-msg-body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.ba-v3-msg-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--ba-card-text);
  line-height: 1.3;
}

.ba-v3-msg-text {
  font-size: 12px;
  color: var(--ba-card-muted);
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-word;
}

.ba-v3-msg-meta {
  display: flex;
  gap: 8px;
  font-size: var(--ba-font-sm);
  color: var(--ba-card-muted);
  margin-top: 2px;
}

.ba-v3-msg-code {
  background: var(--ba-card-tag-bg);
  padding: 1px 6px;
  border-radius: 3px;
}

.ba-v3-msg-actions {
  flex-shrink: 0;
  display: flex;
  align-items: flex-start;
}

.ba-v3-msg-mark {
  background: transparent;
  border: 1px solid var(--ba-button-plain-border, var(--ba-card-border));
  color: var(--ba-button-plain-text, var(--ba-card-text));
  padding: 3px 8px;
  border-radius: 3px;
  cursor: pointer;
  font-size: var(--ba-font-sm);

  &:hover {
    background: var(--ba-button-plain-bg-hover, var(--ba-card-hover-bg));
  }
}

.ba-v3-msg-delete {
  flex-shrink: 0;
  width: 22px;
  height: 22px;
  padding: 0;
  background: transparent;
  border: none;
  border-radius: 4px;
  // 静止态归浅朴素级；hover 保持 danger 语义色
  color: var(--ba-button-plain-light-text, var(--ba-card-muted));
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  margin-left: 4px;
  transition: background 0.15s, color 0.15s;

  svg {
    width: 12px;
    height: 12px;
    fill: none;
    stroke: currentColor;
    stroke-width: 2.5;
    stroke-linecap: round;
    stroke-linejoin: round;
  }

  &:hover {
    background: var(--ba-danger-dim);
    color: var(--ba-accent-danger);
  }

  &:focus-visible {
    outline: 2px solid var(--ba-accent-brand, #3b82f6);
    outline-offset: 1px;
  }
}

.ba-v3-msgs-more {
  align-self: center;
  background: transparent;
  border: 1px solid var(--ba-card-border);
  color: var(--ba-card-muted);
  padding: 6px 16px;
  border-radius: 4px;
  font-size: 12px;
  cursor: pointer;
  margin-top: 8px;

  &:hover:not(:disabled) {
    border-color: var(--ba-button-plain-text-hover, var(--ba-accent-brand, #3b82f6));
    color: var(--ba-button-plain-text-hover, var(--ba-accent-brand, #3b82f6));
  }

  &:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }
}
</style>
