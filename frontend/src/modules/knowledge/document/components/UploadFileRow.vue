<template>
  <div class="ba-v3-upload-row" :class="`is-${item.stage}`">
    <!-- 文件图标 -->
    <div class="ba-v3-upload-icon">
      <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.5">
        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
        <polyline points="14 2 14 8 20 8" />
      </svg>
    </div>

    <!-- 文件信息 + 进度 -->
    <div class="ba-v3-upload-info">
      <div class="ba-v3-upload-name-row">
        <span class="ba-v3-upload-name" :title="item.file.name">{{ item.file.name }}</span>
        <span class="ba-v3-upload-size">{{ formatSize(item.file.size) }}</span>
      </div>
      <!-- 上传中 / 解析中：进度条 -->
      <div
        v-if="item.stage === 'uploading' || item.stage === 'parsing'"
        class="ba-v3-upload-progress"
      >
        <div class="ba-v3-upload-bar">
          <div
            class="ba-v3-upload-bar-fill"
            :style="{ width: `${item.stage === 'parsing' ? 100 : item.progress}%` }"
            :class="{ indeterminate: item.stage === 'parsing' }"
          ></div>
        </div>
        <span class="ba-v3-upload-stage">
          {{ item.stage === 'parsing' ? '解析中…' : `${item.progress}%` }}
        </span>
      </div>
      <!-- 错误信息 -->
      <div v-if="item.stage === 'failed' && item.error" class="ba-v3-upload-error">
        {{ item.error }}
      </div>
    </div>

    <!-- 状态徽章 -->
    <div class="ba-v3-upload-badge">
      <span v-if="item.stage === 'ready'" class="badge-success">✓ 完成</span>
      <span v-else-if="item.stage === 'deduped'" class="badge-deduped">已存在</span>
      <span v-else-if="item.stage === 'failed'" class="badge-failed">失败</span>
    </div>

    <!-- 移除按钮 -->
    <button
      class="ba-v3-upload-remove"
      :disabled="item.stage === 'uploading' || item.stage === 'parsing'"
      :title="item.stage === 'uploading' || item.stage === 'parsing' ? '上传中无法移除' : '移除'"
      @click="$emit('remove')"
    >
      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2">
        <line x1="18" y1="6" x2="6" y2="18" />
        <line x1="6" y1="6" x2="18" y2="18" />
      </svg>
    </button>
  </div>
</template>

<script setup lang="ts">
import type { UploadFileItem } from '../store'

defineProps<{ item: UploadFileItem }>()
defineEmits<{ remove: [] }>()

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}
</script>

<style scoped lang="scss">
.ba-v3-upload-row {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 10px 14px;
  background: var(--ba-card-bg, rgba(255, 255, 255, 0.03));
  border: 1px solid var(--ba-card-border, rgba(255, 255, 255, 0.06));
  border-radius: 6px;
  transition: background 0.15s, border-color 0.15s, color 0.15s;

  &:hover {
    background: var(--ba-card-hover-bg, rgba(255, 255, 255, 0.05));
  }
  &.is-failed {
    border-color: var(--ba-accent-danger, rgba(239, 68, 68, 0.3));
    background: var(--ba-danger-dim, rgba(239, 68, 68, 0.04));
  }
  &.is-ready,
  &.is-deduped {
    border-color: var(--ba-status-success-dim, rgba(34, 197, 94, 0.2));
  }
}

.ba-v3-upload-icon {
  flex-shrink: 0;
  color: var(--ba-accent-brand, #3b82f6);
  opacity: 0.7;
}

.ba-v3-upload-info {
  flex: 1;
  min-width: 0;
}

.ba-v3-upload-name-row {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin-bottom: 4px;
}

.ba-v3-upload-name {
  font-size: 13px;
  color: var(--ba-card-text, rgba(255, 255, 255, 0.9));
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}

.ba-v3-upload-size {
  font-size: 11px;
  color: var(--ba-card-muted, rgba(255, 255, 255, 0.4));
  flex-shrink: 0;
}

.ba-v3-upload-progress {
  display: flex;
  align-items: center;
  gap: 8px;
}

.ba-v3-upload-bar {
  flex: 1;
  height: 3px;
  background: var(--ba-card-bg, rgba(255, 255, 255, 0.08));
  border-radius: 1.5px;
  overflow: hidden;
}

.ba-v3-upload-bar-fill {
  height: 100%;
  background: var(--ba-accent-brand, #3b82f6);
  transition: width 0.2s ease;
  &.indeterminate {
    background: linear-gradient(
      90deg,
      transparent 0%,
      var(--ba-accent-brand, #3b82f6) 50%,
      transparent 100%
    );
    background-size: 200% 100%;
    animation: indeterminate-slide 1.4s ease-in-out infinite;
  }
}

@keyframes indeterminate-slide {
  0% {
    background-position: 200% 0;
  }
  100% {
    background-position: -200% 0;
  }
}

.ba-v3-upload-stage {
  font-size: 11px;
  color: var(--ba-card-muted, rgba(255, 255, 255, 0.6));
  flex-shrink: 0;
  min-width: 50px;
  text-align: right;
}

.ba-v3-upload-error {
  font-size: 11px;
  color: var(--ba-accent-danger, #fca5a5);
  margin-top: 2px;
}

.ba-v3-upload-badge {
  flex-shrink: 0;
  font-size: 11px;
}

.badge-success {
  color: var(--ba-status-success, #4ade80);
}
.badge-deduped {
  color: var(--ba-status-warning, #facc15);
}
.badge-failed {
  color: var(--ba-accent-danger, #f87171);
}

.ba-v3-upload-remove {
  flex-shrink: 0;
  width: 24px;
  height: 24px;
  padding: 0;
  background: transparent;
  border: none;
  // 静止态归浅朴素级；hover 保持 danger 语义色
  color: var(--ba-button-plain-light-text, var(--ba-card-muted, rgba(255, 255, 255, 0.5)));
  cursor: pointer;
  border-radius: 4px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: all 0.15s;

  &:hover:not(:disabled) {
    background: var(--ba-danger-dim, rgba(239, 68, 68, 0.1));
    color: var(--ba-accent-danger, #ef4444);
  }
  &:disabled {
    cursor: not-allowed;
    opacity: 0.3;
  }
}
</style>
