<template>
  <div class="ba-v3-workspace-card ba-v3-doc-card" @click="$emit('preview', document.document_id)">
    <div class="ba-v3-card-icon" :class="iconClass">
      {{ iconChar }}
    </div>
    <div class="ba-v3-card-body">
      <div class="ba-v3-card-title" :title="document.document_title">
        {{ document.document_title }}
      </div>
      <div class="ba-v3-card-meta">
        <span>{{ document.chapter_count }} 章</span>
        <span>{{ formatSize(document.total_chars) }}</span>
      </div>
    </div>
    <div class="ba-v3-card-actions" @click.stop>
      <button class="ba-v3-card-action" title="编辑" @click="$emit('edit', document)">
        <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M12 20h9" />
          <path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4 12.5-12.5z" />
        </svg>
      </button>
      <button class="ba-v3-card-action" title="下载" @click="$emit('download', document)">
        <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M12 3v12m0 0l4-4m-4 4l-4-4M5 21h14" />
        </svg>
      </button>
      <button class="ba-v3-card-action danger" title="删除" @click="$emit('delete', document)">
        <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M3 6h18M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2m2 0v14a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V6" />
        </svg>
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { MineruDocument } from '../../types'

const props = defineProps<{ document: MineruDocument }>()

defineEmits<{
  preview: [documentId: number]
  edit: [document: MineruDocument]
  download: [document: MineruDocument]
  delete: [document: MineruDocument]
}>()

const iconChar = computed(() => {
  const title = props.document.document_title.toLowerCase()
  if (title.endsWith('.pdf')) return 'PDF'
  if (title.endsWith('.docx') || title.endsWith('.doc')) return 'DOC'
  if (title.endsWith('.xlsx') || title.endsWith('.xls')) return 'XLS'
  if (title.endsWith('.pptx') || title.endsWith('.ppt')) return 'PPT'
  if (title.endsWith('.md')) return 'MD'
  if (title.endsWith('.txt')) return 'TXT'
  return '📄'
})

const iconClass = computed(() => {
  const c = iconChar.value.toLowerCase()
  if (['pdf', 'doc', 'xls', 'ppt'].includes(c)) return `ba-v3-doc-icon-${c}`
  return 'ba-v3-doc-icon-default'
})

function formatSize(chars: number): string {
  if (!chars) return '0 字节'
  if (chars < 1024) return `${chars} B`
  if (chars < 1024 * 1024) return `${(chars / 1024).toFixed(1)} KB`
  return `${(chars / 1024 / 1024).toFixed(1)} MB`
}
</script>

<style scoped lang="scss">
.ba-v3-workspace-card {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 14px;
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
  width: 36px;
  height: 36px;
  border-radius: 4px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 10px;
  font-weight: 600;
  flex-shrink: 0;
}

.ba-v3-doc-icon-pdf {
  background: var(--ba-danger-dim);
  color: var(--ba-accent-danger);
}

/* 文件类型色仅作类型标识（非品牌语义）：蓝归 info、绿归 success、橙无专用 token 就近归 warning */
.ba-v3-doc-icon-doc {
  background: var(--ba-status-info-dim);
  color: var(--ba-status-info);
}

.ba-v3-doc-icon-xls {
  background: var(--ba-status-success-dim);
  color: var(--ba-status-success);
}

.ba-v3-doc-icon-ppt {
  background: var(--ba-status-warning-dim);
  color: var(--ba-status-warning);
}

.ba-v3-doc-icon-default {
  font-size: 22px;
  /* 卡片内的浅色小底：用 hover-bg（比 card-bg 略亮）保持图标块与卡片的层次 */
  background: var(--ba-card-hover-bg);
}

.ba-v3-card-body {
  flex: 1;
  min-width: 0;
}

.ba-v3-card-title {
  font-size: 13px;
  color: var(--ba-card-text);
  font-weight: 500;
  margin-bottom: 3px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ba-v3-card-meta {
  font-size: 11px;
  color: var(--ba-card-muted);
  display: flex;
  gap: 12px;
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
  width: 26px;
  height: 26px;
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
