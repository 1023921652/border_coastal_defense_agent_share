<template>
  <div class="ba-v3-chat-view">
    <div
      ref="messagesRef"
      class="ba-v3-messages"
      :class="{ 'ba-v3-selecting-pad': chat.selectionMode }"
      tabindex="0"
      aria-label="聊天消息列表：焦点移入后可用上下方向键浏览消息"
      @keydown="onMessagesKeydown"
    >
      <MessageList :roving-index="roving.activeIndex.value" @open-image="openImage" />
    </div>
    <!-- v-show 不 v-if：保留 InputBar 组件状态/草稿，退出多选即恢复 -->
    <InputBar v-show="!chat.selectionMode" :on-open-parser="props.onOpenParser" />

    <!-- 多选操作栏（微信样式）：多选时替换输入区 —— 已选计数 + 删除/导出/退出三按钮 -->
    <Transition name="ba-v3-select-bar">
      <div v-if="chat.selectionMode" class="ba-v3-select-bar" role="toolbar" aria-label="消息多选操作">
        <span class="ba-v3-select-bar-count">已选 {{ chat.selectedKeys.length }} 条</span>
        <div class="ba-v3-select-bar-actions">
          <button
            class="ba-v3-select-bar-btn danger"
            type="button"
            :disabled="chat.selectedKeys.length === 0 || chat.isDeleting"
            @click="onDeleteSelected"
          >
            <!-- 删除图标（lucide trash-2） -->
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M3 6h18"/>
              <path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/>
              <path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>
              <line x1="10" y1="11" x2="10" y2="17"/>
              <line x1="14" y1="11" x2="14" y2="17"/>
            </svg>
            <span>{{ chat.isDeleting ? '删除中…' : '删除' }}</span>
          </button>
          <button
            class="ba-v3-select-bar-btn"
            type="button"
            :disabled="chat.selectedKeys.length === 0 || chat.isExporting"
            @click="onExportSelected"
          >
            <!-- 下载图标（lucide download） -->
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>
              <polyline points="7 10 12 15 17 10"/>
              <line x1="12" y1="15" x2="12" y2="3"/>
            </svg>
            <span>{{ chat.isExporting ? '导出中…' : '导出' }}</span>
          </button>
          <button
            class="ba-v3-select-bar-btn"
            type="button"
            @click="chat.exitSelection()"
          >
            <!-- 关闭图标（lucide x） -->
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <line x1="18" y1="6" x2="6" y2="18"/>
              <line x1="6" y1="6" x2="18" y2="18"/>
            </svg>
            <span>退出多选</span>
          </button>
        </div>
      </div>
    </Transition>

    <!-- 图片放大弹窗（fixed 定位，挂在 ChatView 内部，KeepAlive 缓存状态） -->
    <ImageModal
      :visible="imageModalVisible"
      :images="imageModalImages"
      @close="imageModalVisible = false"
    />
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { confirmBox } from '@/core/confirm-box'
import MessageList from './MessageList.vue'
import InputBar from './InputBar.vue'
import ImageModal from './ImageModal.vue'
import { useChatStore } from '@/modules/chat/store'
import { useNotify } from '@/core/notify'
import { useRovingList } from '@/core/keyboard'

// 打开文档解析弹窗由 app 壳接线（ChatView 仅透传给 InputBar）
const props = defineProps<{ onOpenParser?: () => void }>()

const chat = useChatStore()
const notify = useNotify()

const imageModalVisible = ref(false)
const imageModalImages = ref<string[]>([])

// ===== 消息键盘漫游 =====
// 焦点留容器（tabindex=0），↑/↓ 在消息间移动视觉高亮 + scrollIntoView 跟随；
// 高亮消息的操作栏随之显出（MessageItem CSS），操作钮是 button 可 Tab 进入。
// 不用 aria-activedescendant：聊天消息非「选项」语义（listbox/option 会把消息
// 念成可选项），SR 用户用浏览模式遍历不受影响
const messagesRef = ref<HTMLElement | null>(null)
const roving = useRovingList({
  count: () => chat.messages.length,
  onMove: (i) => {
    messagesRef.value
      ?.querySelector(`#ba-v3-msg-${i}`)
      ?.scrollIntoView({ block: 'nearest' })
  },
})

function onMessagesKeydown(e: KeyboardEvent) {
  if (roving.handleKeydown(e)) e.preventDefault()
}

function openImage(img: string) {
  imageModalImages.value = [img]
  imageModalVisible.value = true
}

// 导出：结果反馈放组件层（store 保持无 UI 依赖）；多选态由 store 无论成败清理
async function onExportSelected() {
  if (chat.isExporting) return
  try {
    const { count } = await chat.exportSelectedMarkdown()
    if (count > 0) {
      notify.success(`已导出 ${count} 条消息`, { category: 'chat', code: 'chat.export.done' })
    } else {
      notify.warning('选中的消息已不存在', { category: 'chat', code: 'chat.export.empty' })
    }
  } catch (e) {
    console.error('[ChatView] export failed:', e)
    notify.error('导出失败，请重试', { category: 'chat', code: 'chat.export.failed' })
  }
}

// 删除：微信同款确认弹窗（cancel 静默）；后端真删 MySQL + jsonl，刷新不复活
async function onDeleteSelected() {
  if (chat.isDeleting || chat.selectedKeys.length === 0) return
  const n = chat.selectedKeys.length
  try {
    await confirmBox(
      `删除后不可恢复，确定删除选中的 ${n} 条消息吗？`,
      '提示',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return // 用户取消，保持多选态可继续勾选
  }
  try {
    const { count } = await chat.deleteSelected()
    if (count > 0) {
      notify.success(`已删除 ${count} 条消息`, { category: 'chat', code: 'chat.delete.done' })
    } else {
      notify.warning('选中的消息已不存在', { category: 'chat', code: 'chat.delete.empty' })
    }
  } catch (e) {
    console.error('[ChatView] delete failed:', e)
    notify.error('删除失败，请重试', { category: 'chat', code: 'chat.delete.failed' })
  }
}
</script>

<style scoped lang="scss">
// 聊天视图：messages 区 + InputBar，撑满 .ba-v3-main flex 容器
.ba-v3-chat-view {
  position: relative; // 悬浮导出按钮的定位锚
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0; // 让 flex 子项可压缩，MessageList 滚动正常
  overflow: hidden;
  // page.bg 作用于聊天内容区底色（与 Panel 根同源）；文字色归 messages.asst_text
  background: var(--ba-page-bg);
  color: var(--ba-messages-asst-text);
}

// 从 Panel.vue 迁移：原 .ba-v3-messages 样式
.ba-v3-messages {
  flex: 1;
  overflow-y: auto;
  padding: 16px 18px;
  display: flex;
  flex-direction: column;
  gap: 14px;
  scroll-behavior: smooth;
  transition: padding 0.15s ease;

  // 滚动条 hover 放大：轨道恒宽 10px 防内容回流（改 scrollbar width 会让气泡宽度
  // 跳动）；thumb 透明 border + background-clip 让视觉宽度 4px（默认，与全局一致）
  // → 8px（hover 时 border 收窄），仅 thumb 视觉变粗可抓。
  // 触发器必须用 thumb 自身 :hover（与全局 thumb:hover 变色同一条重绘路径，
  // 可靠）——祖先选择器（.messages:hover::-webkit-scrollbar-thumb）驱动伪元素
  // 在 Chromium 有重绘滞后 bug（鼠标离开后 thumb 停留粗态不恢复）；伪元素上
  // transition 同样不可靠（过渡结束态可能不重绘），故不写过渡。
  // 不写 scrollbar-width/color 标准属性：Chromium 121+ 会因此弃用 ::-webkit-*，
  // 砸掉 hover 放大；Firefox 吃原生滚动条（现状即如此，本就粗好抓）。
  &::-webkit-scrollbar {
    width: 10px;
  }
  &::-webkit-scrollbar-track {
    background: transparent;
  }
  &::-webkit-scrollbar-thumb {
    background: var(--ba-scrollbar-thumb);
    border-radius: 4px;
    border: 3px solid transparent; // 默认视觉 4px（10 - 2×3；透明 border 参与 hover 命中）
    background-clip: padding-box;
  }
  &::-webkit-scrollbar-thumb:hover,
  &::-webkit-scrollbar-thumb:active {
    border-width: 1px; // hover/拖动 视觉 8px（10 - 2×1）
    background: var(--ba-scrollbar-thumb-hover);
  }
}

// 多选模式：容器两侧留出勾选圆圈空间（圆圈 absolute 在气泡外侧 ±34px，
// 不加 padding 会被 overflow 裁剪）
.ba-v3-messages.ba-v3-selecting-pad {
  padding-left: 56px;
  padding-right: 56px;
}

// 多选操作栏（微信底部栏样式）：替换输入区位置，横排图标+文字按钮
.ba-v3-select-bar {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 8px 20px;
  background: var(--ba-input-bg);
  border-top: 1px solid var(--ba-input-border);
}

.ba-v3-select-bar-count {
  font-size: 12px;
  color: var(--ba-input-icon);
}

.ba-v3-select-bar-actions {
  display: flex;
  gap: 36px;
}

.ba-v3-select-bar-btn {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  background: none;
  border: none;
  cursor: pointer;
  font-family: inherit;
  color: var(--ba-input-icon);
  font-size: 12px;
  padding: 2px 4px;

  svg {
    width: 20px;
    height: 20px;
    fill: none;
    stroke: currentColor;
    stroke-width: 2;
    stroke-linecap: round;
    stroke-linejoin: round;
  }

  &:hover:not(:disabled) {
    color: var(--ba-accent-brand, #3b82f6);
  }

  &.danger:hover:not(:disabled) {
    color: var(--ba-accent-danger, #dc2626);
  }

  &:disabled {
    opacity: 0.4;
    cursor: not-allowed;
  }

  &:focus-visible {
    outline: 2px solid var(--ba-accent-brand, #3b82f6);
    outline-offset: 2px;
    border-radius: 4px;
  }
}

// 入场：淡入 + 上滑；离场：反向（动效降级同先例）
.ba-v3-select-bar-enter-active,
.ba-v3-select-bar-leave-active {
  transition: opacity 0.15s ease, transform 0.15s ease;
}
.ba-v3-select-bar-enter-from,
.ba-v3-select-bar-leave-to {
  opacity: 0;
  transform: translateY(8px);
}
@media (prefers-reduced-motion: reduce) {
  .ba-v3-select-bar-enter-active,
  .ba-v3-select-bar-leave-active {
    transition: opacity 0.1s ease;
  }
  .ba-v3-select-bar-enter-from,
  .ba-v3-select-bar-leave-to {
    transform: none;
  }
}
</style>
