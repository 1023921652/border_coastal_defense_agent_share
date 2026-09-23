<template>
  <!--
    工作空间文档预览弹层。
    样式 / 尺寸 / 位置与 DocumentDialog 完全对齐：
    - 挂在 panel .ba-v3-body 内（position:absolute; inset:0），避开 header
    - modal 95% × 90% / max 1600px / 圆角 12 / 深色背景
    - markdown 渲染复用 renderDocumentMarkdown（与 ParseResultView 一致）

    由 Panel.vue 渲染（不在 WorkspacePanel 内），workspace store 控制 open/index。
  -->
  <div v-if="open" ref="overlayRef" class="ba-v3-file-preview-overlay" @click.self="onClose">
    <div class="ba-v3-fp-modal" role="dialog" aria-modal="true" aria-label="文档预览">
      <!-- 顶部工具栏 -->
      <div class="ba-v3-fp-header">
        <div class="ba-v3-fp-title" :title="currentDoc?.document_title">
          {{ currentDoc?.document_title || '预览' }}
        </div>
        <div class="ba-v3-fp-counter" v-if="documents.length > 1">
          {{ currentIndex + 1 }} / {{ documents.length }}
        </div>
        <div class="ba-v3-fp-actions">
          <button
            v-if="documents.length > 1"
            class="ba-v3-fp-nav"
            :disabled="currentIndex === 0"
            @click="$emit('prev')"
            title="上一个（←）"
          >
            ‹
          </button>
          <button
            v-if="documents.length > 1"
            class="ba-v3-fp-nav"
            :disabled="currentIndex >= documents.length - 1"
            @click="$emit('next')"
            title="下一个（→）"
          >
            ›
          </button>
          <button class="ba-v3-fp-close" @click="onClose" title="关闭（Esc）">
            <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2">
              <line x1="18" y1="6" x2="6" y2="18" />
              <line x1="6" y1="6" x2="18" y2="18" />
            </svg>
          </button>
        </div>
      </div>

      <!-- 内容区 -->
      <div class="ba-v3-fp-body">
        <div v-if="loading" class="ba-v3-fp-loading">
          <div class="ba-v3-fp-spinner"></div>
          <span>加载中...</span>
        </div>
        <div v-else-if="error" class="ba-v3-fp-error">
          <div class="ba-v3-fp-error-icon">⚠</div>
          <div>{{ error }}</div>
          <button class="ba-v3-fp-fallback-btn" @click="onDownload">
            下载原文件
          </button>
        </div>
        <iframe
          v-else-if="previewType === 'pdf' && pdfUrl"
          :src="pdfUrl"
          class="ba-v3-fp-iframe"
        />
        <img
          v-else-if="previewType === 'image' && imageUrl"
          :src="imageUrl"
          class="ba-v3-fp-image"
        />
        <div
          v-else-if="previewType === 'markdown'"
          class="ba-v3-fp-markdown"
          v-html="renderedMarkdown"
        />
        <div v-else class="ba-v3-fp-fallback">
          <div class="ba-v3-fp-fallback-icon">📄</div>
          <div>无法预览此格式，请下载查看</div>
          <button class="ba-v3-fp-fallback-btn" @click="onDownload">
            下载文件
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch, nextTick } from 'vue'
import type { MineruDocument } from '../../types'
import { getDocumentMarkdown, downloadDocumentRaw } from '../../api'
import { saveBlobAs } from '@/core/utils/download'
import { renderDocumentMarkdown } from '../../composables/useDocumentMarkdown'
import { registerShortcut, useFocusTrap } from '@/core/keyboard'

const props = defineProps<{
  open: boolean
  documents: MineruDocument[]
  currentIndex: number
}>()

const emit = defineEmits<{
  close: []
  next: []
  prev: []
}>()

const loading = ref(false)
const error = ref<string | null>(null)
const markdownContent = ref('')
const pdfUrl = ref<string | null>(null)
const imageUrl = ref<string | null>(null)

const currentDoc = computed(() => props.documents[props.currentIndex] || null)

const previewType = computed<'markdown' | 'pdf' | 'image' | 'office' | 'unknown'>(() => {
  const doc = currentDoc.value
  if (!doc) return 'unknown'
  const title = doc.document_title.toLowerCase()
  if (title.endsWith('.md')) return 'markdown'
  if (title.endsWith('.txt')) return 'markdown'
  if (title.endsWith('.pdf')) return 'pdf'
  if (title.endsWith('.png') || title.endsWith('.jpg') || title.endsWith('.jpeg') || title.endsWith('.webp')) return 'image'
  if (title.endsWith('.docx') || title.endsWith('.xlsx') || title.endsWith('.pptx')) return 'office'
  // 无扩展名默认尝试 markdown（从 Milvus 拼接）
  return 'markdown'
})

// 复用 DocumentDialog 的 markdown 渲染器：html:true（信任后端可信源）+ 代码高亮 + 链接安全
const renderedMarkdown = computed(() => renderDocumentMarkdown(markdownContent.value))

function onClose() {
  emit('close')
  cleanupUrls()
}

function cleanupUrls() {
  if (pdfUrl.value) {
    URL.revokeObjectURL(pdfUrl.value)
    pdfUrl.value = null
  }
  if (imageUrl.value) {
    URL.revokeObjectURL(imageUrl.value)
    imageUrl.value = null
  }
}

async function onDownload() {
  if (!currentDoc.value) return
  try {
    const { blob, filename } = await downloadDocumentRaw(currentDoc.value.document_id)
    saveBlobAs(blob, filename)
  } catch (e) {
    console.error('[FilePreview] download failed:', e)
  }
}

async function loadPreview() {
  if (!currentDoc.value) return
  cleanupUrls()
  markdownContent.value = ''
  error.value = null
  loading.value = true
  try {
    if (previewType.value === 'markdown') {
      const res = await getDocumentMarkdown(currentDoc.value.document_id)
      markdownContent.value = res.markdown
    } else if (previewType.value === 'pdf' || previewType.value === 'image') {
      const { blob } = await downloadDocumentRaw(currentDoc.value.document_id)
      const url = URL.createObjectURL(blob)
      if (previewType.value === 'pdf') pdfUrl.value = url
      else imageUrl.value = url
    } else if (previewType.value === 'office') {
      // Phase 2：暂不支持 docx/xlsx/pptx 前端预览
      error.value = 'Office 文档暂不支持在线预览，请下载查看'
    }
  } catch (e) {
    error.value = '加载失败'
    console.error('[FilePreview] loadPreview failed:', e)
  } finally {
    loading.value = false
  }
}

// 切换文档时重新加载
watch(
  () => [props.open, props.currentIndex],
  ([isOpen]) => {
    if (isOpen) void loadPreview()
  },
)

// ===== 键盘控制（registry + 焦点陷阱） =====
// Esc 关闭 / ← → 翻页：modal 级（400）——压过 DocumentDialog（overlay 300）
// 与 Panel Esc 链（100），同层弹窗由 registry 优先级天然让权（原 querySelector
// 白名单删除）。iframe（pdf 预览）获焦时事件不冒泡到父文档，Esc 仅在预览
// 焦点回到面板后生效（浏览器限制，非缺陷）。
const overlayRef = ref<HTMLElement | null>(null)
const disposers: Array<() => void> = []

const trap = useFocusTrap(() => overlayRef.value?.querySelector<HTMLElement>('.ba-v3-fp-modal') ?? null, {
  initialFocus: () => overlayRef.value?.querySelector<HTMLElement>('.ba-v3-fp-close') ?? null,
})

onMounted(() => {
  disposers.push(
    registerShortcut({
      id: 'file-preview.close',
      combo: 'escape',
      kind: 'modal',
      allowInInput: true,
      when: () => props.open,
      handler: () => onClose(),
    }),
    registerShortcut({
      id: 'file-preview.prev',
      combo: 'arrowleft',
      kind: 'modal',
      allowInInput: true,
      when: () => props.open && props.currentIndex > 0,
      handler: () => emit('prev'),
    }),
    registerShortcut({
      id: 'file-preview.next',
      combo: 'arrowright',
      kind: 'modal',
      allowInInput: true,
      when: () => props.open && props.currentIndex < props.documents.length - 1,
      handler: () => emit('next'),
    }),
  )
})
onBeforeUnmount(() => {
  for (const dispose of disposers) dispose()
  trap.deactivate()
})

watch(
  () => props.open,
  async (isOpen) => {
    await nextTick()
    if (isOpen) {
      trap.activate()
    } else {
      trap.deactivate()
      cleanupUrls()
    }
  },
)
</script>

<style scoped lang="scss">
// 与 DocumentDialog.vue 的 .ba-v3-doc-overlay 完全对齐
.ba-v3-file-preview-overlay {
  position: absolute;
  inset: 0;
  z-index: 200;
  background: var(--ba-dialog-overlay);
  backdrop-filter: blur(4px);
  display: flex;
  align-items: center;
  justify-content: center;
  animation: ba-v3-fp-fade-in 0.2s ease;
}

// 与 .ba-v3-doc-modal 同款尺寸 / 圆角 / 阴影 / 背景
.ba-v3-fp-modal {
  width: 95%;
  height: 90%;
  max-width: 1600px;
  background: var(--ba-dialog-bg, #0f172a);
  border: 1px solid var(--ba-dialog-border);
  border-radius: 12px;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  box-shadow: 0 20px 60px var(--ba-dialog-shadow);
}

.ba-v3-fp-header {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 20px;
  border-bottom: 1px solid var(--ba-dialog-border);
}

.ba-v3-fp-title {
  flex: 1;
  font-size: 14px;
  color: var(--ba-card-text);
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ba-v3-fp-counter {
  font-size: 12px;
  color: var(--ba-card-muted);
}

.ba-v3-fp-actions {
  display: flex;
  gap: 4px;
}

.ba-v3-fp-nav,
.ba-v3-fp-close {
  // 翻页/关闭归浅朴素级：透明底无边（hover 才显底/边）；close 的 danger hover 见下方覆盖
  background: transparent;
  border: 1px solid var(--ba-button-plain-light-border, transparent);
  color: var(--ba-button-plain-light-text, var(--ba-card-muted));
  width: 30px;
  height: 30px;
  border-radius: 6px;
  cursor: pointer;
  font-size: 16px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: all 0.15s;

  &:hover:not(:disabled) {
    border-color: var(--ba-button-plain-light-text-hover, var(--ba-accent-brand, #3b82f6));
    color: var(--ba-button-plain-light-text-hover, var(--ba-accent-brand, #3b82f6));
    background: var(--ba-button-plain-light-bg-hover, var(--ba-card-hover-bg));
  }

  &:disabled {
    opacity: 0.35;
    cursor: not-allowed;
  }
}

.ba-v3-fp-close {
  &:hover:not(:disabled) {
    border-color: var(--ba-accent-danger);
    color: var(--ba-accent-danger);
    background: var(--ba-danger-dim);
  }
}

// body 改为 flex-start 起始：原 align-items: center 在内容高于容器时
// 会把顶部裁掉且无法滚回（已知 flexbox 限制）。pdf/image 用 margin:auto 自居中。
.ba-v3-fp-body {
  flex: 1;
  overflow: auto;
  display: flex;
  align-items: flex-start;
  justify-content: center;
  padding: 20px 28px;
}

.ba-v3-fp-loading,
.ba-v3-fp-error,
.ba-v3-fp-fallback {
  color: var(--ba-card-muted);
  text-align: center;
  font-size: 14px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  margin: auto;
}

.ba-v3-fp-spinner {
  width: 32px;
  height: 32px;
  border: 2px solid var(--ba-dialog-border);
  border-top-color: var(--ba-accent-brand, #3b82f6);
  border-radius: 50%;
  animation: ba-v3-fp-spin 0.8s linear infinite;
}

@keyframes ba-v3-fp-spin {
  to {
    transform: rotate(360deg);
  }
}

.ba-v3-fp-error-icon {
  font-size: 32px;
  color: var(--ba-status-warning);
}

.ba-v3-fp-fallback-icon {
  font-size: 48px;
  color: var(--ba-card-muted);
}

.ba-v3-fp-fallback-btn {
  background: transparent;
  border: 1px solid var(--ba-button-plain-border, var(--ba-card-border));
  color: var(--ba-button-plain-text, var(--ba-card-text));
  padding: 6px 16px;
  border-radius: 4px;
  cursor: pointer;
  font-size: 12px;

  &:hover {
    background: var(--ba-button-plain-bg-hover, var(--ba-card-hover-bg));
  }
}

/* pdf iframe 与 image 走 margin:auto 实现居中（避开 flexbox top-clipping 坑） */
/* 预览底色跟随主题：PDF 加载前 / 失败 / 透明图片时避免突兀的浏览器默认白底 */
.ba-v3-fp-iframe,
.ba-v3-fp-image {
  max-width: 100%;
  max-height: 100%;
  border: none;
  margin: auto;
  border-radius: 4px;
  background: var(--ba-dialog-bg);
}

.ba-v3-fp-image {
  object-fit: contain;
}

// markdown 区块：复用 ParseResultView.vue 的样式片段，与 .ba-v3-parse-content 同款
.ba-v3-fp-markdown {
  color: var(--ba-card-text);
  font-size: 14px;
  line-height: 1.7;
  max-width: 1100px;
  width: 100%;
  margin: 0 auto;
  text-align: left;
  padding-top: 4px;

  :deep(h1),
  :deep(h2),
  :deep(h3),
  :deep(h4) {
    margin: 1.4em 0 0.6em;
    color: var(--ba-card-text);
    font-weight: 600;
    line-height: 1.3;
  }
  :deep(h1) {
    font-size: 1.4em;
    padding-bottom: 0.3em;
    border-bottom: 1px solid var(--ba-dialog-border);
  }
  :deep(h2) {
    font-size: 1.25em;
  }
  :deep(h3) {
    font-size: 1.1em;
  }
  :deep(p) {
    margin: 0.5em 0;
  }
  :deep(ul),
  :deep(ol) {
    padding-left: 1.5em;
    margin: 0.5em 0;
  }
  :deep(li) {
    margin: 0.25em 0;
  }
  :deep(table) {
    width: 100%;
    border-collapse: collapse;
    margin: 0.8em 0;
    font-size: 13px;
    overflow: hidden;
    border-radius: 4px;
  }
  :deep(th),
  :deep(td) {
    border: 1px solid var(--ba-dialog-border);
    padding: 6px 10px;
    text-align: left;
    vertical-align: top;
  }
  :deep(th) {
    background: var(--ba-card-bg);
    font-weight: 600;
    color: var(--ba-card-text);
  }
  :deep(img) {
    max-width: 100%;
    height: auto;
    border-radius: 4px;
    margin: 0.5em 0;
    display: block;
  }
  :deep(code) {
    background: var(--ba-card-bg);
    padding: 2px 6px;
    border-radius: 3px;
    font-size: 0.9em;
    font-family: 'Consolas', 'Monaco', monospace;
    color: var(--ba-card-text);
  }
  // 代码块底：原 rgba(0,0,0,0.4) 黑叠底在浅色主题下会让继承的主题文字不可读，
  // 改用 card-hover-bg（嵌入暗表面 token），由主题保证与正文/内联 code 的层次
  :deep(pre) {
    background: var(--ba-card-hover-bg);
    padding: 12px 14px;
    border-radius: 6px;
    overflow-x: auto;
    margin: 0.6em 0;
  }
  :deep(pre code) {
    background: transparent;
    padding: 0;
  }
  :deep(blockquote) {
    margin: 0.6em 0;
    padding: 0.4em 1em;
    border-left: 3px solid var(--ba-accent-brand, #3b82f6);
    background: var(--ba-card-bg);
    color: var(--ba-card-muted);
  }
  :deep(a) {
    color: var(--ba-accent-brand, #3b82f6);
    text-decoration: none;
    &:hover {
      text-decoration: underline;
    }
  }
}

@keyframes ba-v3-fp-fade-in {
  from {
    opacity: 0;
  }
  to {
    opacity: 1;
  }
}
</style>
