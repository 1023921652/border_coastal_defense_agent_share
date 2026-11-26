<template>
  <div class="ba-v3-workspace-tabs">
    <button
      v-for="t in tabs"
      :key="t.id"
      class="ba-v3-workspace-tab"
      :class="{ active: modelValue === t.id, disabled: t.disabled }"
      @click="onClick(t)"
    >
      <span class="ba-v3-workspace-tab-label">{{ t.label }}</span>
      <span v-if="t.disabled" class="ba-v3-tab-badge">敬请期待</span>
    </button>
  </div>
</template>

<script setup lang="ts">
import type { WorkspaceTab } from '../../types'

const props = defineProps<{ modelValue: WorkspaceTab }>()
const emit = defineEmits<{ 'update:modelValue': [tab: WorkspaceTab] }>()

interface TabDef {
  id: WorkspaceTab
  label: string
  disabled?: boolean
}

// 2026-11 需求裁定：「用户偏好」「token统计」仅隐藏入口，功能代码全部保留
// （组件/API/类型/分支渲染不动）——恢复时解注释下面两行即可。
const tabs: TabDef[] = [
  { id: 'knowledge', label: '知识库' },
  { id: 'shortcuts', label: '快捷访问' },
  // { id: 'preferences', label: '用户偏好' },
  // { id: 'models', label: 'token统计' },
]

// 避免 noUnusedParameters：用 void 标记
void props

function onClick(t: TabDef) {
  if (t.disabled) return
  emit('update:modelValue', t.id)
}
</script>

<style scoped lang="scss">
.ba-v3-workspace-tabs {
  display: flex;
  gap: 4px;
  padding: 8px 16px;
  border-bottom: 1px solid var(--ba-card-border);
}

.ba-v3-workspace-tab {
  // tab 归浅朴素级：透明底文字钮，hover 才显底；active 为选中态保持 plain 组
  background: transparent;
  border: 1px solid transparent;
  color: var(--ba-button-plain-light-text, var(--ba-card-muted));
  padding: 6px 14px;
  border-radius: 6px;
  font-size: 13px;
  cursor: pointer;
  transition: all 0.15s ease;
  display: inline-flex;
  align-items: center;
  gap: 6px;

  &:hover:not(.disabled):not(.active) {
    color: var(--ba-button-plain-light-text-hover, var(--ba-card-text));
    background: var(--ba-button-plain-light-bg-hover, var(--ba-card-hover-bg));
  }

  &.active {
    color: var(--ba-button-plain-text-hover, var(--ba-card-text));
    background: var(--ba-button-plain-bg, transparent);
    border-color: var(--ba-button-plain-border, transparent);
  }

  &.disabled {
    color: var(--ba-card-muted);
    cursor: not-allowed;
  }
}

.ba-v3-tab-badge {
  font-size: 10px;
  background: var(--ba-card-tag-bg);
  color: var(--ba-card-muted);
  padding: 1px 6px;
  border-radius: 8px;
}
</style>
