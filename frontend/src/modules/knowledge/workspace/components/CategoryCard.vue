<template>
  <div
    class="ba-v3-workspace-card ba-v3-category-card"
    :class="{ 'ba-v3-category-card-virtual': category.is_virtual }"
    @click="$emit('open', category.is_virtual ? 'uncategorized' : category.id)"
  >
    <div class="ba-v3-card-icon">
      <svg viewBox="0 0 24 24" width="32" height="32" fill="none" stroke="currentColor" stroke-width="1.5">
        <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z" />
      </svg>
    </div>
    <div class="ba-v3-card-body">
      <div class="ba-v3-card-title">
        {{ category.name }}
        <span
          v-if="category.is_virtual"
          class="ba-v3-card-tag ba-v3-tag-virtual"
          >系统</span
        >
        <span
          v-else-if="category.visibility === 'private'"
          class="ba-v3-card-tag ba-v3-tag-private"
          >私有</span
        >
        <span v-else class="ba-v3-card-tag ba-v3-tag-public">公开</span>
      </div>
      <div class="ba-v3-card-meta">
        <span>{{ category.document_count }} 篇文档</span>
        <span v-if="category.description" class="ba-v3-card-desc">{{ category.description }}</span>
      </div>
    </div>
    <div v-if="!category.is_virtual" class="ba-v3-card-actions" @click.stop>
      <button class="ba-v3-card-action" title="导出" @click="$emit('export', category)">
        <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M12 3v12m0 0l-4-4m4 4l4-4M5 21h14" />
        </svg>
      </button>
      <button class="ba-v3-card-action" title="编辑" @click="$emit('edit', category)">
        <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M12 20h9" />
          <path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4 12.5-12.5z" />
        </svg>
      </button>
      <button class="ba-v3-card-action danger" title="删除" @click="$emit('delete', category)">
        <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M3 6h18M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2m2 0v14a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V6" />
        </svg>
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
import type { MineruCategory } from '../../types'

defineProps<{ category: MineruCategory }>()
defineEmits<{
  /** id='uncategorized' 表虚拟「未分类」条目；store.navigateToCategory 分支处理 */
  open: [id: number | 'uncategorized']
  edit: [category: MineruCategory]
  export: [category: MineruCategory]
  delete: [category: MineruCategory]
}>()
</script>

<style scoped lang="scss">
.ba-v3-workspace-card {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 14px 16px;
  background: var(--ba-card-bg);
  border: 1px solid var(--ba-card-border);
  border-radius: 8px;
  cursor: pointer;
  transition: all 0.15s ease;

  &:hover {
    background: var(--ba-card-hover-bg);
    border-color: var(--ba-button-plain-border, var(--ba-card-border));
  }
}

.ba-v3-card-icon {
  color: var(--ba-accent-brand);
  flex-shrink: 0;
}

.ba-v3-card-body {
  flex: 1;
  min-width: 0;
}

.ba-v3-card-title {
  font-size: 14px;
  color: var(--ba-card-text);
  font-weight: 500;
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 4px;
}

.ba-v3-card-meta {
  font-size: 12px;
  color: var(--ba-card-muted);
  display: flex;
  gap: 12px;
}

.ba-v3-card-desc {
  max-width: 280px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ba-v3-card-tag {
  font-size: 10px;
  padding: 1px 6px;
  border-radius: 8px;
  font-weight: 400;
}

.ba-v3-tag-public {
  background: var(--ba-status-success-dim);
  color: var(--ba-status-success);
}

.ba-v3-tag-private {
  background: var(--ba-status-warning-dim);
  color: var(--ba-status-warning);
}

.ba-v3-tag-virtual {
  background: var(--ba-card-tag-bg);
  color: var(--ba-card-muted);
}

/* 虚拟「未分类」条目样式：虚线边框 + 灰色调，与真实分类区分 */
.ba-v3-category-card-virtual {
  border-style: dashed;
  border-color: var(--ba-card-border);
  background: var(--ba-card-bg);

  .ba-v3-card-icon {
    color: var(--ba-card-muted);
  }
}

.ba-v3-card-actions {
  display: flex;
  gap: 4px;
  opacity: 0;
  transition: opacity 0.15s ease;
}

.ba-v3-workspace-card:hover .ba-v3-card-actions {
  opacity: 1;
}

.ba-v3-card-action {
  // 图标钮归浅朴素级：静止态无边（border 默认透明），hover 才显边/底；danger hover 语义色不动
  background: transparent;
  border: 1px solid var(--ba-button-plain-light-border, transparent);
  color: var(--ba-button-plain-light-text, var(--ba-card-muted));
  width: 28px;
  height: 28px;
  border-radius: 4px;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: all 0.15s ease;

  &:hover {
    border-color: var(--ba-button-plain-text-hover, var(--ba-accent-brand, #3b82f6));
    color: var(--ba-button-plain-text-hover, var(--ba-accent-brand, #3b82f6));
  }

  &.danger:hover {
    border-color: var(--ba-danger-dim);
    color: var(--ba-accent-danger);
  }
}
</style>
