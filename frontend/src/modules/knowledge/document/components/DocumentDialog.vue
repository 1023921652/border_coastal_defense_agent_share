<template>
  <!--
    文档解析和上传弹层（覆盖整个 panel，含侧边栏）。
    自建 overlay（不用 el-dialog）：position:absolute + inset:0，
    挂在 Panel.vue 根节点下，随 panel 几何自适应。
  -->
  <div v-if="dialog.open" ref="overlayRef" class="ba-v3-doc-overlay" role="dialog" aria-modal="true" aria-label="文档解析与上传">
    <div class="ba-v3-doc-modal">
      <!-- 顶部：Tab + 关闭 -->
      <header class="ba-v3-doc-header">
        <div class="ba-v3-doc-tabs">
          <button
            :class="{ active: dialog.activeTab === 'parse' }"
            @click="dialog.setTab('parse')"
          >
            文档解析
          </button>
          <button
            :class="{ active: dialog.activeTab === 'upload' }"
            @click="dialog.setTab('upload')"
          >
            上传知识库
          </button>
        </div>
        <button class="ba-v3-doc-close" title="关闭（Esc）" @click="dialog.closeDialog()">
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2">
            <line x1="18" y1="6" x2="6" y2="18" />
            <line x1="6" y1="6" x2="18" y2="18" />
          </svg>
        </button>
      </header>

      <!-- Tab 1：文档解析 -->
      <div v-if="dialog.activeTab === 'parse'" class="ba-v3-doc-parse-body">
        <aside class="ba-v3-doc-parse-left">
          <label class="ba-v3-doc-dropzone">
            <input type="file" hidden :accept="ACCEPT" @change="onPick" />
            <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.5">
              <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
              <polyline points="17 8 12 3 7 8" />
              <line x1="12" y1="3" x2="12" y2="15" />
            </svg>
            <span>{{ dialog.parseFile ? '更换文件' : '点击上传单个文件' }}</span>
            <div class="hint">支持 PDF / Word / Excel / PPT</div>
          </label>

          <div v-if="dialog.parseFile" class="ba-v3-doc-file-info">
            <div class="name" :title="dialog.parseFile.name">{{ dialog.parseFile.name }}</div>
            <div class="size">{{ formatSize(dialog.parseFile.size) }}</div>
            <button class="remove" @click="dialog.setParseFile(null)">移除</button>
          </div>

          <button
            class="ba-v3-doc-primary-btn"
            :disabled="!dialog.parseFile || dialog.parsing"
            @click="dialog.runParse()"
          >
            {{ dialog.parsing ? '解析中…' : '开始解析' }}
          </button>

          <div v-if="dialog.parseError" class="ba-v3-doc-error">{{ dialog.parseError }}</div>

          <div v-if="dialog.parseResult" class="ba-v3-doc-export-row">
            <button @click="exportOriginal">
              <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2">
                <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                <polyline points="7 10 12 15 17 10" />
                <line x1="12" y1="15" x2="12" y2="3" />
              </svg>
              导出原文件
            </button>
            <button @click="exportMarkdown">
              <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2">
                <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
                <polyline points="14 2 14 8 20 8" />
              </svg>
              导出 Markdown
            </button>
          </div>
        </aside>

        <section v-if="dialog.parseResult" class="ba-v3-doc-parse-right">
          <ParseResultView :result="dialog.parseResult" />
        </section>

        <div v-else class="ba-v3-doc-placeholder">
          <svg viewBox="0 0 24 24" width="48" height="48" fill="none" stroke="currentColor" stroke-width="1">
            <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
            <polyline points="14 2 14 8 20 8" />
          </svg>
          <p v-if="dialog.parsing">解析中…</p>
          <template v-else>
            <p>上传文件并点击「开始解析」</p>
            <p class="sub-hint">解析模式不入库，仅本地预览</p>
          </template>
        </div>
      </div>

      <!-- Tab 2：上传知识库 -->
      <div v-else class="ba-v3-doc-upload-body">
        <div class="ba-v3-doc-upload-actions">
          <label class="ba-v3-doc-dropzone ba-v3-doc-dropzone-small">
            <input type="file" hidden :accept="ACCEPT" multiple @change="onPickMultiple" />
            <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.5">
              <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
              <polyline points="17 8 12 3 7 8" />
              <line x1="12" y1="3" x2="12" y2="15" />
            </svg>
            <span>添加文件（可多选）</span>
          </label>
          <button
            class="ba-v3-doc-primary-btn"
            :disabled="!dialog.uploadFiles.length || dialog.uploading"
            @click="dialog.openTargetDialog()"
          >
            上传到知识库
          </button>
        </div>

        <div v-if="!dialog.uploadFiles.length" class="ba-v3-doc-placeholder">
          <p>添加文件后选择目标知识库批量上传</p>
          <p class="sub-hint">单文件上限 50MB</p>
        </div>

        <div v-else class="ba-v3-doc-upload-list">
          <UploadFileRow
            v-for="item in dialog.uploadFiles"
            :key="item.id"
            :item="item"
            @remove="dialog.removeFile(item.id)"
          />
        </div>
      </div>

      <!-- 二级弹窗：选目标 -->
      <TargetSelectDialog v-if="dialog.showTargetDialog" />
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref, watch, nextTick } from 'vue'
import { useDocumentDialogStore } from '../store'
import { saveBlobAs } from '@/core/utils/download'
import { registerShortcut, useFocusTrap } from '@/core/keyboard'
import ParseResultView from './ParseResultView.vue'
import UploadFileRow from './UploadFileRow.vue'
import TargetSelectDialog from './TargetSelectDialog.vue'

const dialog = useDocumentDialogStore()

const ACCEPT = '.pdf,.docx,.doc,.xlsx,.xls,.pptx,.ppt,.md,.txt'

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

function onPick(e: Event) {
  const target = e.target as HTMLInputElement
  if (!target.files || !target.files.length) return
  const file = target.files[0]
  // 50MB 预检
  if (file.size > 50 * 1024 * 1024) {
    dialog.setParseFile(null)
    return
  }
  dialog.setParseFile(file)
  target.value = '' // 允许选同一文件触发 change
}

function onPickMultiple(e: Event) {
  const target = e.target as HTMLInputElement
  if (!target.files || !target.files.length) return
  dialog.addFiles(Array.from(target.files))
  target.value = ''
}

// ============ 导出 ============
function exportOriginal() {
  const f = dialog.parseFile
  if (!f) return
  // File 本身就是 Blob 子类；saveBlobAs 内部会创建 + 释放 object URL
  saveBlobAs(f, f.name)
}

function exportMarkdown() {
  const r = dialog.parseResult
  if (!r) return
  // 反向：把 markdown 内的 base64 data URL 还原为 images/{sha}.jpg 引用，
  // 减小文件体积 + 防止某些 md 查看器不支持过长 data URL
  let md = r.markdown
  for (const img of r.images) {
    md = md.split(img.data_url).join(`images/${img.sha}.jpg`)
  }
  const blob = new Blob([md], { type: 'text/markdown;charset=utf-8' })
  saveBlobAs(blob, `${r.document_title}.md`)
}

// ============ 键盘控制（core/keyboard registry + 焦点陷阱） ============
// Esc 关闭：overlay 级快捷键（优先级 300 压过 Panel Esc 链 100）；
// 二级 TargetSelectDialog 打开时由其 modal 级 Esc（400）接管，when 谓词让权
const overlayRef = ref<HTMLElement | null>(null)
let disposeEsc: () => void = () => {}

const trap = useFocusTrap(() => overlayRef.value, {
  initialFocus: () => overlayRef.value?.querySelector<HTMLElement>('.ba-v3-doc-close') ?? null,
})

watch(
  () => dialog.open,
  async (open) => {
    await nextTick() // v-if 渲染完成后再取容器
    if (open) {
      trap.activate()
    } else {
      trap.deactivate()
    }
  },
)

onMounted(() => {
  disposeEsc = registerShortcut({
    id: 'document-dialog.close',
    combo: 'escape',
    kind: 'overlay',
    allowInInput: true,
    when: () => dialog.open && !dialog.showTargetDialog,
    handler: () => dialog.closeDialog(),
  })
})
onBeforeUnmount(() => {
  disposeEsc()
  trap.deactivate()
})
</script>

<style scoped lang="scss">
.ba-v3-doc-overlay {
  position: absolute;
  inset: 0;
  z-index: 200; // 高于 sidebar-toggle(10) + resize 手柄(60-61)
  background: var(--ba-dialog-overlay, rgba(0, 0, 0, 0.65));
  backdrop-filter: blur(4px);
  display: flex;
  align-items: center;
  justify-content: center;
  animation: fade-in 0.2s ease;
}

.ba-v3-doc-modal {
  width: 95%;
  height: 90%;
  max-width: 1600px;
  background: var(--ba-dialog-bg, #0f172a);
  border: 1px solid var(--ba-dialog-border, rgba(255, 255, 255, 0.08));
  border-radius: 12px;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  box-shadow: 0 20px 60px var(--ba-dialog-shadow, rgba(0, 0, 0, 0.5));
}

.ba-v3-doc-header {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 20px;
  border-bottom: 1px solid var(--ba-card-border, rgba(255, 255, 255, 0.06));
}

.ba-v3-doc-tabs {
  display: flex;
  gap: 4px;

  button {
    // tab 归浅朴素级：透明底文字钮，hover 才显底；active 为选中态保持 plain 组
    padding: 6px 16px;
    background: transparent;
    border: none;
    color: var(--ba-button-plain-light-text, var(--ba-card-muted, rgba(255, 255, 255, 0.55)));
    cursor: pointer;
    border-radius: 6px;
    font-size: 13px;
    transition: all 0.15s;

    &:hover {
      color: var(--ba-button-plain-light-text-hover, var(--ba-card-text, rgba(255, 255, 255, 0.8)));
      background: var(--ba-button-plain-light-bg-hover, var(--ba-card-hover-bg, rgba(255, 255, 255, 0.04)));
    }
    &.active {
      background: var(--ba-button-plain-bg, rgba(255, 255, 255, 0.06));
      color: var(--ba-button-plain-text-hover, #ffffff);
    }
  }
}

.ba-v3-doc-close {
  width: 28px;
  height: 28px;
  padding: 0;
  background: transparent;
  border: none;
  border-radius: 6px;
  // 静止态归浅朴素级；hover 保持 danger 语义色
  color: var(--ba-button-plain-light-text, var(--ba-card-muted, rgba(255, 255, 255, 0.55)));
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: all 0.15s;

  &:hover {
    background: var(--ba-danger-dim, rgba(239, 68, 68, 0.08));
    color: var(--ba-accent-danger, #ef4444);
  }
}

// ============ Tab 1: 解析 ============
.ba-v3-doc-parse-body {
  flex: 1;
  display: flex;
  min-height: 0;
}

.ba-v3-doc-parse-left {
  width: 280px;
  flex-shrink: 0;
  padding: 16px;
  border-right: 1px solid var(--ba-card-border, rgba(255, 255, 255, 0.06));
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.ba-v3-doc-parse-right {
  flex: 1;
  overflow-y: auto;
  padding: 20px 28px;
  min-width: 0;
}

.ba-v3-doc-placeholder {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  color: var(--ba-card-muted);

  p {
    font-size: 13px;
    margin: 0;
  }
  .sub-hint {
    font-size: 11px;
    color: var(--ba-card-muted);
  }
}

// ============ 上传 dropzone ============
.ba-v3-doc-dropzone {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 24px 12px;
  background: var(--ba-card-bg, rgba(255, 255, 255, 0.02));
  border: 1px dashed var(--ba-card-border, rgba(255, 255, 255, 0.12));
  border-radius: 8px;
  cursor: pointer;
  color: var(--ba-card-muted, rgba(255, 255, 255, 0.55));
  text-align: center;
  transition: all 0.15s;

  span {
    font-size: 12px;
  }
  .hint {
    font-size: 11px;
    color: var(--ba-card-muted);
  }

  &:hover {
    border-color: var(--ba-button-plain-text-hover, var(--ba-accent-brand, #3b82f6));
    background: var(--ba-button-plain-bg-hover, rgba(255, 255, 255, 0.06));
    color: var(--ba-button-plain-text-hover, var(--ba-accent-brand, #3b82f6));
  }

  &.ba-v3-doc-dropzone-small {
    flex-direction: row;
    padding: 8px 14px;
    gap: 6px;
  }
}

.ba-v3-doc-file-info {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 12px;
  background: var(--ba-button-plain-bg, rgba(255, 255, 255, 0.04));
  border: 1px solid var(--ba-button-plain-border, rgba(71, 85, 105, 0.5));
  border-radius: 6px;

  .name {
    font-size: 13px;
    color: var(--ba-card-text, rgba(255, 255, 255, 0.9));
    word-break: break-all;
  }
  .size {
    font-size: 11px;
    color: var(--ba-card-muted, rgba(255, 255, 255, 0.5));
  }
  .remove {
    align-self: flex-start;
    margin-top: 4px;
    padding: 2px 8px;
    background: transparent;
    border: 1px solid var(--ba-accent-danger, rgba(239, 68, 68, 0.3));
    border-radius: 3px;
    color: var(--ba-accent-danger, #f87171);
    font-size: 11px;
    cursor: pointer;
    &:hover {
      background: var(--ba-danger-dim, rgba(239, 68, 68, 0.08));
    }
  }
}

.ba-v3-doc-primary-btn {
  // 实心主操作按钮（开始解析 / 上传到知识库）：直接消费实心按钮组 token
  background: var(--ba-button-primary, #3b82f6);
  border: 1px solid var(--ba-button-primary, #3b82f6);
  color: var(--ba-button-text, #ffffff);
  padding: 5px 12px;
  border-radius: 4px;
  font-size: 12px;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  transition: all 0.15s ease;

  &:hover:not(:disabled) {
    background: var(--ba-button-hover, #2563eb);
    border-color: var(--ba-button-hover, #2563eb);
  }
  // 两按钮有禁用逻辑（未选文件/解析中/上传中），保留
  &:disabled {
    opacity: 0.4;
    cursor: not-allowed;
  }
}

.ba-v3-doc-error {
  padding: 8px 12px;
  background: var(--ba-danger-dim, rgba(239, 68, 68, 0.08));
  border: 1px solid var(--ba-accent-danger, rgba(239, 68, 68, 0.2));
  border-radius: 6px;
  color: var(--ba-accent-danger, #fca5a5);
  font-size: 12px;
}

.ba-v3-doc-export-row {
  display: flex;
  flex-direction: column;
  gap: 6px;

  button {
    padding: 6px 12px;
    background: transparent;
    border: 1px solid var(--ba-card-border, rgba(255, 255, 255, 0.12));
    border-radius: 4px;
    color: var(--ba-card-text, rgba(255, 255, 255, 0.7));
    font-size: 12px;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    transition: all 0.15s;

    &:hover {
      border-color: var(--ba-button-plain-text-hover, var(--ba-accent-brand, #3b82f6));
      color: var(--ba-button-plain-text-hover, var(--ba-accent-brand, #3b82f6));
    }
  }
}

// ============ Tab 2: 上传 ============
.ba-v3-doc-upload-body {
  flex: 1;
  display: flex;
  flex-direction: column;
  padding: 20px 28px;
  gap: 16px;
  min-height: 0;
}

.ba-v3-doc-upload-actions {
  display: flex;
  gap: 12px;
  align-items: center;
  flex-shrink: 0;
}

.ba-v3-doc-upload-list {
  flex: 1;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-right: 4px;
}

@keyframes fade-in {
  from {
    opacity: 0;
  }
  to {
    opacity: 1;
  }
}
</style>
