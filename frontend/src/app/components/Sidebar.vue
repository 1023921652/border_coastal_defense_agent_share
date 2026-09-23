<template>
  <div class="ba-v3-sidebar-sections">
    <div v-for="group in sidebar.groups" :key="group.id" class="ba-v3-sidebar-group">
      <!-- 分组标题：role=button + Enter/Space 折叠 + aria-expanded/controls 手风琴语义 -->
      <div
        class="ba-v3-sidebar-header"
        role="button"
        tabindex="0"
        :aria-expanded="openGroups.has(group.id)"
        :aria-controls="`ba-v3-sidebar-items-${group.id}`"
        @click="toggle(group.id)"
        @keydown="onHeaderKeydown($event, group.id)"
      >
        <span class="ba-v3-sidebar-icon">{{ group.icon }}</span>
        <span class="ba-v3-sidebar-label">{{ group.label }}</span>
        <span class="ba-v3-sidebar-chevron" :class="{ expanded: openGroups.has(group.id) }">▼</span>
      </div>
      <div
        :id="`ba-v3-sidebar-items-${group.id}`"
        class="ba-v3-sidebar-tasks"
        :class="{ show: openGroups.has(group.id) }"
      >
        <!-- 真 button（原生 Tab/Enter/Space 可用）+ ↑/↓ 组内焦点快速漫游 -->
        <button
          v-for="item in group.items"
          :key="item.id"
          type="button"
          class="ba-v3-sidebar-task"
          @click="onSelect(item)"
          @keydown="onItemKeydown"
        >
          {{ item.label }}
        </button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import { useChatStore } from '@/modules/chat/store'
import { useSettingsStore } from '@/core/stores/settings'
import { useUiStore } from '@/core/stores/ui'
import { useSidebarStore } from '@/core/stores/sidebar'
import type { SidebarItemConfig } from '@/core/stores/sidebar'

const chat = useChatStore()
const settings = useSettingsStore()
const ui = useUiStore()
const sidebar = useSidebarStore()

// 手风琴：同时至多一组展开；初始展开第一组（动态配置下组 id 不定，不硬编码）
const openGroups = ref<Set<string>>(new Set(sidebar.groups[0] ? [sidebar.groups[0].id] : []))

function toggle(id: string) {
  // 已展开 → 折叠；未展开 → 唯一展开（其余组自动折叠）
  openGroups.value = openGroups.value.has(id) ? new Set<string>() : new Set([id])
}

// 标题键盘：Enter / Space 与点击等效（role=button 的标准交互）
function onHeaderKeydown(e: KeyboardEvent, id: string) {
  if (e.key === 'Enter' || e.key === ' ') {
    e.preventDefault()
    toggle(id)
  }
}

// 组内项 ↑/↓：在同级 button 间循环移动真焦点（Tab 逐个可用，方向键快速漫游）
function onItemKeydown(e: KeyboardEvent) {
  if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return
  e.preventDefault()
  const cur = e.currentTarget as HTMLButtonElement | null
  if (!cur?.parentElement) return
  const siblings = Array.from(
    cur.parentElement.querySelectorAll<HTMLButtonElement>('button.ba-v3-sidebar-task'),
  )
  const idx = siblings.indexOf(cur)
  if (idx < 0 || !siblings.length) return
  const next =
    e.key === 'ArrowDown'
      ? (idx + 1) % siblings.length
      : (idx - 1 + siblings.length) % siblings.length
  siblings[next]?.focus()
}

// 配置热更新（loadFromServer / 保存回写整体替换 groups）：当前展开 id 仍在新配置中
// 则保留（保存无关编辑不跳动），失效（典型：删了展开中的组）→ 重置为新首组
watch(
  () => sidebar.groups,
  (groups) => {
    const ids = new Set(groups.map((g) => g.id))
    const kept = [...openGroups.value].filter((id) => ids.has(id))
    if (kept.length) {
      if (kept.length !== openGroups.value.size) openGroups.value = new Set(kept)
      return
    }
    openGroups.value = groups[0] ? new Set([groups[0].id]) : new Set()
  },
  { deep: false },
)

async function onSelect(item: SidebarItemConfig) {
  if (chat.isActionPrompt(item.prompt)) {
    // __ACTION__:export:report 等
    const parts = item.prompt.replace('__ACTION__:', '').split(':')
    handleAction(parts)
    return
  }
  // 普通 prompt：先切回 chat 视图（确保用户看到流式响应），再发送
  settings.setPanelOpen(true)
  ui.setView('chat')
  await chat.sendStream(item.prompt)
}

function handleAction(parts: string[]) {
  const [kind, subtype] = parts
  console.log('[action]', kind, subtype)
  // TODO: 触发对应 UI（export panel / slice grid / screenshot）
}
</script>

<style scoped lang="scss">
.ba-v3-sidebar-sections {
  padding: 6px 0;
}

.ba-v3-sidebar-header {
  display: flex;
  align-items: center;
  padding: 10px 14px;
  cursor: pointer;
  transition: background 0.2s, color 0.2s;
  user-select: none;
}

.ba-v3-sidebar-header:hover {
  background: var(--ba-sidebar-hover-bg);
}

.ba-v3-sidebar-icon {
  margin-right: 8px;
  font-size: 15px;
}

.ba-v3-sidebar-label {
  flex: 1;
  font-size: 13px;
  font-weight: 500;
  color: var(--ba-sidebar-text);
}

.ba-v3-sidebar-chevron {
  font-size: 10px;
  color: var(--ba-sidebar-muted);
  transition: transform 0.25s;
}

.ba-v3-sidebar-chevron.expanded {
  transform: rotate(180deg);
}

.ba-v3-sidebar-tasks {
  max-height: 0;
  overflow: hidden;
  transition: max-height 0.3s var(--ba-transition);
}

// 动态组选项数不定：60vh 上限 + 组内滚动，防长列表截断
.ba-v3-sidebar-tasks.show {
  max-height: 60vh;
  overflow-y: auto;
}

.ba-v3-sidebar-task {
  // button 化后重置原生样式，保持原 div 视觉
  display: block;
  width: 100%;
  text-align: left;
  background: transparent;
  border: none;
  font-family: inherit;
  padding: 7px 14px 7px 38px;
  font-size: 13px;
  color: var(--ba-sidebar-muted);
  cursor: pointer;
  transition: color 0.2s, background 0.2s, padding-left 0.2s;
}

.ba-v3-sidebar-task:hover {
  color: var(--ba-sidebar-active);
  background: var(--ba-sidebar-active-bg);
  padding-left: 42px;
}
</style>
