<template>
  <!--
    二级弹层：选目标知识库 + 文件夹 + 可见性。
    叠在主弹层（z-index 200）之上，z-index 300。
    自建 overlay，不用 el-dialog（避免 Teleport to body 超出主弹层）。
  -->
  <div ref="overlayRef" class="ba-v3-target-overlay" @click.self="close">
    <div class="ba-v3-target-modal" role="dialog" aria-modal="true" aria-label="选择目标知识库">
      <header class="ba-v3-target-header">
        <span>选择目标知识库</span>
        <button class="ba-v3-target-close" title="取消" @click="close">✕</button>
      </header>

      <div class="ba-v3-target-body">
        <!-- 知识库 -->
        <div class="ba-v3-target-field">
          <label>知识库</label>
          <el-select
            v-model="localCategoryId"
            placeholder="选择知识库"
            :loading="loadingCategories"
            popper-class="ba-v3-target-popper"
            @change="onCategoryChange"
          >
            <el-option
              v-for="c in categories"
              :key="c.id"
              :label="`${c.name}（${c.document_count} 篇）`"
              :value="c.id"
            />
          </el-select>
        </div>

        <!-- 文件夹（可选） -->
        <div class="ba-v3-target-field">
          <label>文件夹（可选）</label>
          <el-select
            v-model="localFolderId"
            placeholder="知识库根目录"
            :disabled="!localCategoryId || loadingFolders"
            :loading="loadingFolders"
            popper-class="ba-v3-target-popper"
            clearable
          >
            <el-option
              v-for="f in folders"
              :key="f.id"
              :label="f.name"
              :value="f.id"
            />
          </el-select>
          <div class="hint">不选则上传到知识库根目录；可见性继承自所选知识库</div>
        </div>
      </div>

      <footer class="ba-v3-target-footer">
        <button class="ba-v3-target-btn-cancel" @click="close">取消</button>
        <button
          class="ba-v3-target-btn-confirm"
          :disabled="!localCategoryId || uploading"
          @click="onConfirm"
        >
          {{ uploading ? '上传中…' : `上传 ${dialog.uploadFiles.length} 个文件` }}
        </button>
      </footer>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, watch, onMounted, onBeforeUnmount } from 'vue'
import { useNotify } from '@/core/notify'
import { useDocumentDialogStore } from '../store'
import { registerShortcut, useFocusTrap } from '@/core/keyboard'
import * as wsApi from '../../api'
import type { MineruCategory, MineruFolder } from '../../types'

const dialog = useDocumentDialogStore()
const notify = useNotify()

// ===== 键盘控制 =====
// 本弹窗为 v-if 挂载（DocumentDialog 控制）：onMounted 注册 / 卸载注销天然对齐。
// modal 级 Esc（400）：压过一级弹层（overlay 300）与 Panel Esc 链（100）。
// el-select 下拉（popper 挂 body，不进 registry）打开时 Esc 让权先关下拉。
const overlayRef = ref<HTMLElement | null>(null)
let disposeEsc: () => void = () => {}

const trap = useFocusTrap(() => overlayRef.value?.querySelector<HTMLElement>('.ba-v3-target-modal') ?? null)

function isSelectPopperOpen(): boolean {
  // EP popper 隐藏时 display:none；可见即下拉展开中
  return Boolean(
    document.querySelector('.ba-v3-target-popper:not([style*="display: none"])'),
  )
}

onMounted(() => {
  trap.activate()
  disposeEsc = registerShortcut({
    id: 'target-select-dialog.close',
    combo: 'escape',
    kind: 'modal',
    allowInInput: true,
    handler: () => {
      // 下拉展开时让权：返回 false 放行事件，EP 自己的 Esc 处理关下拉
      // （若在此吃掉事件，EP 收不到 keydown，下拉关不掉）
      if (isSelectPopperOpen()) return false
      close()
    },
  })
})
onBeforeUnmount(() => {
  disposeEsc()
})

// 本地副本：用户在弹窗内改 category/folder，点确认才同步到 store
const localCategoryId = ref<number | null>(dialog.targetCategoryId)
const localFolderId = ref<number | null>(dialog.targetFolderId)

const categories = ref<MineruCategory[]>([])
const folders = ref<MineruFolder[]>([])
const loadingCategories = ref(false)
const loadingFolders = ref(false)
const uploading = ref(false)

onMounted(async () => {
  await loadCategories()
})

async function loadCategories() {
  loadingCategories.value = true
  try {
    categories.value = await wsApi.listCategories()
  } catch (e) {
    console.error('[TargetSelectDialog] listCategories failed:', e)
    notify.error('加载知识库列表失败', { category: 'workspace', code: 'workspace.category.load_failed' })
  } finally {
    loadingCategories.value = false
  }
}

async function onCategoryChange(categoryId: number | null) {
  localFolderId.value = null
  folders.value = []
  if (!categoryId) return
  loadingFolders.value = true
  try {
    folders.value = await wsApi.listFolders(categoryId, null)
  } catch (e) {
    console.error('[TargetSelectDialog] listFolders failed:', e)
    notify.error('加载文件夹列表失败', { category: 'workspace', code: 'workspace.folder.load_failed' })
  } finally {
    loadingFolders.value = false
  }
}

// 初次进入时若已有 categoryId（用户改过），加载文件夹
watch(
  localCategoryId,
  (v) => {
    if (v && !folders.value.length) {
      void onCategoryChange(v)
    }
  },
  { immediate: true },
)

function close() {
  dialog.showTargetDialog = false
}

async function onConfirm() {
  if (!localCategoryId.value) {
    notify.warning('请选择知识库', { category: 'workspace', code: 'workspace.form.category_required' })
    return
  }
  if (!categories.value.length) {
    notify.warning('请先在工作空间创建知识库', { category: 'workspace', code: 'workspace.form.no_category' })
    return
  }
  // 同步到 store（visibility 由后端继承父 category，前端不传）
  dialog.setTarget(localCategoryId.value, localFolderId.value)
  // 触发批量上传（store 内部串行）
  uploading.value = true
  try {
    await dialog.submitUpload()
  } finally {
    uploading.value = false
  }
}
</script>

<style scoped lang="scss">
.ba-v3-target-overlay {
  position: absolute;
  inset: 0;
  z-index: 300; // 叠在主弹层（z-index 200）之上
  background: var(--ba-dialog-overlay, rgba(0, 0, 0, 0.5));
  display: flex;
  align-items: center;
  justify-content: center;
  animation: fade-in 0.15s ease;
}

.ba-v3-target-modal {
  width: 460px;
  max-width: 90%;
  background: var(--ba-dialog-bg, #0f172a);
  border: 1px solid var(--ba-dialog-border, rgba(255, 255, 255, 0.08));
  border-radius: 10px;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  box-shadow: 0 20px 60px var(--ba-dialog-shadow, rgba(0, 0, 0, 0.5));
}

.ba-v3-target-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 18px;
  border-bottom: 1px solid var(--ba-card-border, rgba(255, 255, 255, 0.06));
  font-size: 14px;
  color: var(--ba-card-text, rgba(255, 255, 255, 0.9));
  font-weight: 500;
}

.ba-v3-target-close {
  // 浅朴素级：透明底图标钮，hover 才显底
  background: transparent;
  border: none;
  color: var(--ba-button-plain-light-text, var(--ba-card-muted, rgba(255, 255, 255, 0.5)));
  cursor: pointer;
  font-size: 16px;
  line-height: 1;
  padding: 2px 6px;
  border-radius: 4px;
  &:hover {
    background: var(--ba-button-plain-light-bg-hover, var(--ba-card-hover-bg, rgba(255, 255, 255, 0.06)));
    color: var(--ba-button-plain-light-text-hover, var(--ba-card-text, rgba(255, 255, 255, 0.85)));
  }
}

.ba-v3-target-body {
  padding: 16px 18px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.ba-v3-target-field {
  display: flex;
  flex-direction: column;
  gap: 6px;

  label {
    font-size: 12px;
    color: var(--ba-card-text, rgba(255, 255, 255, 0.65));
  }
  .hint {
    font-size: 11px;
    color: var(--ba-card-muted, rgba(255, 255, 255, 0.4));
  }
}

.ba-v3-target-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding: 12px 18px;
  border-top: 1px solid var(--ba-card-border, rgba(255, 255, 255, 0.06));
}

.ba-v3-target-btn-cancel,
.ba-v3-target-btn-confirm {
  padding: 6px 16px;
  border-radius: 4px;
  font-size: 13px;
  cursor: pointer;
  border: 1px solid transparent;
  transition: all 0.15s;
}

.ba-v3-target-btn-cancel {
  background: transparent;
  border-color: var(--ba-button-plain-border, var(--ba-card-border, rgba(255, 255, 255, 0.12)));
  color: var(--ba-button-plain-text, var(--ba-card-text, rgba(255, 255, 255, 0.7)));
  &:hover {
    background: var(--ba-button-plain-bg-hover, var(--ba-card-hover-bg, rgba(255, 255, 255, 0.05)));
  }
}

.ba-v3-target-btn-confirm {
  background: var(--ba-button-primary, #3b82f6);
  color: var(--ba-button-text, #fff);
  &:hover:not(:disabled) {
    background: var(--ba-button-hover, #2563eb);
  }
  &:disabled {
    opacity: 0.4;
    cursor: not-allowed;
  }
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

<!-- 全局样式（非 scoped）：el-select popper 默认 teleport 到 body，
     z-index 2000+ 远低于 .ba-v3-panel(z-index 99998)，会被 panel 完全遮挡。
     用 popper-class + !important 提升到 panel 之上 -->
<style lang="scss">
.ba-v3-target-popper {
  z-index: 100000 !important;
}
</style>
