<template>
  <div class="ba-v3-workspace-breadcrumb">
    <div class="ba-v3-breadcrumb-trail">
      <template v-for="(item, idx) in items" :key="idx">
        <span v-if="idx > 0" class="ba-v3-breadcrumb-sep">/</span>
        <button
          class="ba-v3-breadcrumb-item"
          :class="{ active: idx === items.length - 1 }"
          @click="$emit('navigate', item)"
        >
          {{ item.title }}
        </button>
      </template>
    </div>
    <button
      v-if="items.length > 1"
      class="ba-v3-breadcrumb-back"
      title="返回上一层"
      @click="$emit('back')"
    >
      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2">
        <path d="M15 18l-6-6 6-6" />
      </svg>
      返回
    </button>
  </div>
</template>

<script setup lang="ts">
import type { WorkspaceLayer } from '../../types'

// categoryId 类型扩展 'uncategorized'：虚拟「未分类」条目（id=0 sentinel）
defineProps<{
  items: Array<{
    title: string
    layer: WorkspaceLayer
    categoryId?: number | 'uncategorized' | null
    folderId?: number | null
  }>
}>()

defineEmits<{
  navigate: [
    item: {
      title: string
      layer: WorkspaceLayer
      categoryId?: number | 'uncategorized' | null
      folderId?: number | null
    },
  ]
  back: []
}>()
</script>

<style scoped lang="scss">
.ba-v3-workspace-breadcrumb {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 16px;
  font-size: 13px;
  color: var(--ba-card-muted);
}

.ba-v3-breadcrumb-trail {
  display: flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
}

.ba-v3-breadcrumb-sep {
  color: var(--ba-card-muted);
}

.ba-v3-breadcrumb-item {
  // 面包屑段归浅朴素级：透明底文字钮，hover 显底；active 为定位态保持 card 组
  background: transparent;
  border: none;
  color: var(--ba-button-plain-light-text, var(--ba-card-muted));
  cursor: pointer;
  padding: 4px 8px;
  border-radius: 4px;
  font-size: 13px;
  transition: all 0.15s ease;

  &:hover:not(.active) {
    color: var(--ba-button-plain-light-text-hover, var(--ba-card-text));
    background: var(--ba-button-plain-light-bg-hover, var(--ba-card-hover-bg));
  }

  &.active {
    color: var(--ba-card-text);
    cursor: default;
  }
}

.ba-v3-breadcrumb-back {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  background: transparent;
  border: 1px solid var(--ba-card-border);
  color: var(--ba-card-muted);
  padding: 4px 10px;
  border-radius: 4px;
  font-size: 12px;
  cursor: pointer;
  white-space: nowrap;
  transition: all 0.15s ease;

  &:hover {
    border-color: var(--ba-button-plain-border, var(--ba-card-border));
    color: var(--ba-button-plain-text-hover, var(--ba-card-text));
    background: var(--ba-button-plain-bg-hover, var(--ba-card-hover-bg));
  }
}
</style>
