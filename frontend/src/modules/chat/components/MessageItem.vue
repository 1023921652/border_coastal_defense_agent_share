<template>
  <div
    class="ba-v3-message"
    :class="[
      `ba-v3-message-${msg.role}`,
      msg.status ? `ba-v3-status-${msg.status}` : '',
      {
        'ba-v3-message-editing': isEditing,
        'ba-v3-selecting': chat.selectionMode,
        'ba-v3-msg-selected': selected,
      },
    ]"
    :data-msg-id="msg.id ?? msg.message_uuid"
  >
    <!-- 气泡层 wrapper：多选圆圈的定位锚（stretch 拉满根盒 → 圆圈 x 固定行左；
         工具栏留根级 → wrapper 高 = 气泡高，圆圈垂直居中于气泡本体） -->
    <div class="ba-v3-bubble-wrap">
      <!-- 多选模式：微信桌面端风格圆形勾选框（隐藏 input 保留无障碍语义 + 白勾 SVG） -->
      <label
        v-if="chat.selectionMode && msgKey"
        class="ba-v3-msg-check"
        :class="{ checked: selected }"
      >
        <input
          type="checkbox"
          :checked="selected"
          @change="chat.toggleSelection(msgKey)"
        />
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <polyline points="20 6 9 17 4 12"/>
        </svg>
      </label>

      <div class="ba-v3-bubble" @click="onBubbleClick">
      <!-- 思考过程折叠区（内含 tool 徽章堆叠）：发送瞬间（streaming 占位）即挂载
           空折叠框作 loading 指示；流式中自动展开实时显示，thinkingDone 后自动折叠，
           正文只剩最终汇总。thinking 不持久化，但 toolHistory 落盘 → 刷新后折叠态
           仍可展开回看工具记录。 -->
      <ThinkingBlock v-if="showThinking" :msg="msg" />
      <!-- assistant markdown 渲染 -->
      <div
        v-if="msg.role === 'assistant' && renderedContent"
        class="markdown-body"
        v-html="renderedContent"
      />
      <!-- user 非编辑态：纯文本 -->
      <div v-else-if="msg.role === 'user' && !isEditing" class="ba-v3-message-user-text">{{ msg.content }}</div>
      <!-- user 编辑态：textarea（Esc 取消 / Cmd+Ctrl+Enter 发送） -->
      <textarea
        v-else-if="msg.role === 'user' && isEditing"
        ref="editTextareaRef"
        v-model="editingContent"
        class="ba-v3-message-edit-input"
        rows="1"
        @input="autoResize"
        @keydown.esc.prevent="cancelEdit"
        @keydown.meta.enter.prevent="sendEdit"
        @keydown.ctrl.enter.prevent="sendEdit"
      />
      <!-- 兜底：role 既非 user 也非 assistant（理论不触发；防渲染空） -->
      <div v-else>{{ msg.content }}</div>
      <!-- 图片附件：asset:// 走懒加载 + LRU 缓存；data: 直接渲染 -->
      <div v-if="displayImages.length && !isEditing" class="ba-v3-msg-images">
        <img
          v-for="(url, i) in displayImages"
          :key="i"
          :src="url"
          loading="lazy"
          class="ba-v3-msg-image"
          @click="$emit('open-image', url)"
          @error="onImgError(i)"
        />
      </div>
      <!-- 失败重发按钮（Phase 5 新增） -->
      <button
        v-if="msg.status === 'failed'"
        class="ba-v3-retry-btn"
        type="button"
        @click="onRetry"
      >
        重发
      </button>
      <!-- 错误详情 -->
      <div v-if="msg.error" class="ba-v3-msg-error">{{ msg.error }}</div>

      <!-- 编辑态右下角：取消 / 发送 -->
      <div v-if="isEditing" class="ba-v3-message-edit-actions">
        <button class="ba-v3-msg-btn ba-v3-msg-btn-cancel" type="button" @click="cancelEdit">取消</button>
        <button
          class="ba-v3-msg-btn ba-v3-msg-btn-send"
          type="button"
          :disabled="!editingContent.trim() || chat.isProcessing"
          @click="sendEdit"
        >{{ chat.isProcessing ? '发送中…' : '发送' }}</button>
      </div>
      </div>
    </div>

    <!-- hover 工具栏：复制 + 编辑（仅 user 且非流式、非多选）+ 多选开关 -->
    <div v-if="!isEditing" class="ba-v3-message-actions">
      <button
        class="ba-v3-msg-action-btn"
        type="button"
        :title="copied ? '已复制' : '复制'"
        :aria-label="copied ? '已复制' : '复制'"
        @click="onCopy"
      >
        <!-- 复制图标（lucide copy：两矩形） -->
        <svg v-if="!copied" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <rect x="9" y="9" width="13" height="13" rx="2" ry="2"/>
          <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>
        </svg>
        <!-- ✓ 反馈图标（lucide check） -->
        <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <polyline points="20 6 9 17 4 12"/>
        </svg>
      </button>
      <button
        v-if="msg.role === 'user' && !chat.isProcessing && !chat.selectionMode"
        class="ba-v3-msg-action-btn"
        type="button"
        title="编辑"
        aria-label="编辑"
        @click="startEdit"
      >
        <!-- 编辑图标（lucide edit：pencil） -->
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M12 20h9"/>
          <path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4 12.5-12.5z"/>
        </svg>
      </button>
      <!-- 多选开关：非多选模式进入（并选中本条）；多选模式中切换为退出 -->
      <button
        class="ba-v3-msg-action-btn"
        type="button"
        :title="chat.selectionMode ? '退出多选 (Esc)' : '多选'"
        :aria-label="chat.selectionMode ? '退出多选' : '多选'"
        @click="chat.selectionMode ? chat.exitSelection() : chat.enterSelection(msgKey)"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path v-if="!chat.selectionMode" d="m3 17 2 2 4-4"/>
          <path v-if="!chat.selectionMode" d="m3 7 2 2 4-4"/>
          <path v-if="!chat.selectionMode" d="M13 6h8"/>
          <path v-if="!chat.selectionMode" d="M13 12h8"/>
          <path v-if="!chat.selectionMode" d="M13 18h8"/>
          <path v-if="chat.selectionMode" d="M18 6 6 18"/>
          <path v-if="chat.selectionMode" d="m6 6 12 12"/>
        </svg>
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watchEffect, onBeforeUnmount, nextTick } from 'vue'
import { renderMarkdown } from '@/modules/chat/composables/useMarkdown'
import type { ChatMessage } from '@/modules/chat/types'
import { useChatStore } from '@/modules/chat/store'
import { useNotify } from '@/core/notify'
import { downloadAsset } from '@/modules/chat/api/history'
import { cacheGet, cachePut } from '@/modules/chat/imageStore'
import { copyText } from '@/modules/chat/utils/clipboard'
import { messageKeyOf } from '@/modules/chat/utils/exportMarkdown'
import ThinkingBlock from './ThinkingBlock.vue'

const props = defineProps<{ msg: ChatMessage }>()

// 思考折叠框挂载条件：streaming 占位（发送瞬间）即挂载——空折叠框作 loading 指示；
// 结束后仅在有可回看内容时保留（thinkingHistory / thinking / 持久化的 toolHistory），
// 纯 content 流（flag off）结束即消失不留痕
const showThinking = computed(() =>
  props.msg.role === 'assistant' && (
    props.msg.status === 'streaming'
    || !!props.msg.thinkingHistory?.length
    || !!props.msg.thinking
    || !!props.msg.toolHistory?.length
  ))
defineEmits<{ 'open-image': [img: string] }>()

const chat = useChatStore()
const notify = useNotify()
const renderedContent = computed(() => renderMarkdown(props.msg.content || ''))

// ============ 多选导出 ============
// key 与 MessageList 渲染 key 同源（id ?? uuid）；空 key 不可选（防多条碰撞）
const msgKey = computed(() => messageKeyOf(props.msg))
const selected = computed(() => chat.selectionMode && chat.isSelected(msgKey.value))
function onBubbleClick(e: MouseEvent) {
  if (!chat.selectionMode || !msgKey.value) return
  // 链接跳转 / 图片预览 / 重发按钮等原生行为优先，不误触勾选
  if ((e.target as HTMLElement).closest('a, img, button, textarea')) return
  chat.toggleSelection(msgKey.value)
}

// ObjectURL 生命周期：asset:// → blob:（onBeforeUnmount 必须 revoke 防 leak）
const objectUrls = new Map<string, string>()
const PLACEHOLDER = 'data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHdpZHRoPSI4MCIgaGVpZ2h0PSI4MCI+PHJlY3Qgd2lkdGg9IjgwIiBoZWlnaHQ9IjgwIiBmaWxsPSIjMjQzNDQ3Ii8+PHRleHQgeD0iNDAiIHk9IjQ1IiBmaWxsPSIjOTRhM2I4IiBmb250LXNpemU9IjEwIiB0ZXh0LWFuY2hvcj0ibWlkZGxlIj7miKrlm77niYc8L3RleHQ+PC9zdmc+'

const displayImages = ref<string[]>([])

async function resolveImageUrl(url: string): Promise<string> {
  // data: URL 直接渲染
  if (url.startsWith('data:')) return url
  // blob: 直接渲染（已 cache）
  if (url.startsWith('blob:')) return url
  // asset:// 协议 → 解 assetId → LRU 缓存查 → 缓存 miss 则下载
  const m = url.match(/^asset:\/\/(.+)$/)
  if (!m) return url
  const assetId = m[1]
  // 已生成 objectURL：复用
  const cached = objectUrls.get(assetId)
  if (cached) return cached

  // 内存 LRU 缓存
  let blob = await cacheGet(assetId)
  if (!blob) {
    try {
      const threadId = chat.activeThreadId || ''
      if (!threadId) return PLACEHOLDER
      blob = await downloadAsset(threadId, assetId)
      // 写入 LRU 缓存（fire-and-forget）
      void cachePut(assetId, blob)
    } catch (e) {
      console.warn('[MessageItem] download asset failed:', e)
      return PLACEHOLDER
    }
  }
  const objUrl = URL.createObjectURL(blob)
  objectUrls.set(assetId, objUrl)
  return objUrl
}

async function refreshDisplayImages() {
  const src = props.msg.images ?? []
  if (!src.length) {
    displayImages.value = []
    return
  }
  const resolved = await Promise.all(src.map(resolveImageUrl))
  displayImages.value = resolved
}

watchEffect(() => {
  // 响应 props.msg.images 变化（含 optimistic UI swap）
  void refreshDisplayImages()
})

function onImgError(i: number) {
  // 下载失败 / blob 损坏 → 占位
  const cur = displayImages.value[i]
  if (cur && !cur.startsWith('data:image/svg')) {
    displayImages.value[i] = PLACEHOLDER
  }
}

function onRetry() {
  const id = props.msg.id
  if (id !== undefined) void chat.retrySend(id)
}

// ============ 复制 / 编辑（user + assistant 通用复制；仅 user 编辑）============
// 编辑态：纯组件 local state，不进 chat store；编辑后调 sendStream 走标准发送路径
// 复制：navigator.clipboard 主路径 + execCommand 兜底；✓ 微反馈 1.5s
const editingContent = ref('')
const isEditing = ref(false)
const editTextareaRef = ref<HTMLTextAreaElement | null>(null)
const copied = ref(false)
let copyFeedbackTimer: ReturnType<typeof setTimeout> | null = null

function startEdit() {
  // 入口 v-if 已守卫 chat.isProcessing；这里二次校验防极端 race
  if (chat.isProcessing) return
  editingContent.value = props.msg.content || ''
  isEditing.value = true
  // autofocus + 光标定位末尾（用户可直接续写而非覆盖）+ 自适应高度
  void nextTick(() => {
    const ta = editTextareaRef.value
    if (!ta) return
    ta.focus()
    const len = ta.value.length
    ta.setSelectionRange(len, len)
    autoResize()
  })
}

function cancelEdit() {
  isEditing.value = false
  editingContent.value = ''
}

function autoResize() {
  const ta = editTextareaRef.value
  if (!ta) return
  ta.style.height = 'auto'
  // 最小 60px / 最大 240px，超出内部滚动
  ta.style.height = `${Math.min(Math.max(ta.scrollHeight, 60), 240)}px`
}

async function sendEdit() {
  const text = editingContent.value.trim()
  if (!text) {
    notify.warning('内容不能为空', { category: 'chat', code: 'chat.edit.empty' })
    return
  }
  if (chat.isProcessing) {
    notify.warning('请等待当前回复完成', { category: 'chat', code: 'chat.edit.busy' })
    return
  }
  // 先退出编辑态再发送：即使 sendStream 失败也退（失败由 store SSE error chunk 处理）
  isEditing.value = false
  editingContent.value = ''
  // 作为新消息发送（原消息保留）—— 与 InputBar 走同一 sendStream 路径
  await chat.sendStream(text)
}

async function onCopy() {
  const ok = await copyText(props.msg.content || '')
  if (ok) {
    // ✓ 微反馈 1.5s
    copied.value = true
    if (copyFeedbackTimer) clearTimeout(copyFeedbackTimer)
    copyFeedbackTimer = setTimeout(() => {
      copied.value = false
      copyFeedbackTimer = null
    }, 1500)
    notify.success('已复制', { category: 'system', code: 'system.message.copied' })
  } else {
    notify.error('复制失败，请手动选择文本', { category: 'system', code: 'system.message.copy_failed' })
  }
}

onBeforeUnmount(() => {
  // 清理复制反馈 timer，防 unmount 后回调触发 ref 写入
  if (copyFeedbackTimer) {
    clearTimeout(copyFeedbackTimer)
    copyFeedbackTimer = null
  }
  // 防 blob: 泄漏：组件销毁前 revoke 所有 objectURL
  objectUrls.forEach((url) => URL.revokeObjectURL(url))
  objectUrls.clear()
})
</script>

<style scoped lang="scss">
// v3 .ba-v3-message 样式
// column 布局：气泡 + 工具栏垂直堆叠；工具栏 align-self: flex-end 贴气泡右下角
.ba-v3-message {
  display: flex;
  flex-direction: column;
  max-width: 85%;
  position: relative;
  align-items: flex-start;
}

.ba-v3-message-user {
  align-self: flex-end;
}

.ba-v3-message-assistant {
  align-self: flex-start;
}

.ba-v3-bubble {
  padding: 10px 14px;
  border-radius: var(--ba-radius-lg);
  line-height: 1.7;
  word-break: break-word;
  font-size: var(--ba-font-base);
  // hover 态背景色平滑过渡（user_hover / asst_hover）
  transition: background 0.15s;
}

.ba-v3-message-user .ba-v3-bubble {
  background: var(--ba-messages-user-bg);
  color: var(--ba-messages-user-text);
  border-bottom-right-radius: var(--ba-radius-sm);
  box-shadow: var(--ba-shadow-sm);

  &:hover {
    background: var(--ba-messages-user-hover);
  }
}

.ba-v3-message-assistant .ba-v3-bubble {
  background: var(--ba-messages-asst-bg);
  border: 1px solid var(--ba-sidebar-border);
  color: var(--ba-messages-asst-text);
  border-bottom-left-radius: var(--ba-radius-sm);

  &:hover {
    background: var(--ba-messages-asst-hover);
  }
}

.ba-v3-message-assistant :deep(strong) {
  color: var(--ba-messages-link);
}

.ba-v3-msg-images {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 8px;
}

.ba-v3-msg-image {
  width: 80px;
  height: 80px;
  object-fit: cover;
  border-radius: var(--ba-radius-sm);
  cursor: pointer;
  border: 1px solid var(--ba-sidebar-border);
  transition: transform 0.15s;
}

.ba-v3-msg-image:hover {
  transform: scale(1.05);
}

// status='uploading' 时半透明 + 进度感
.ba-v3-status-uploading {
  opacity: 0.65;
}
.ba-v3-status-failed .ba-v3-bubble {
  border: 1px solid var(--ba-messages-danger);
}

.ba-v3-retry-btn {
  margin-top: 6px;
  padding: 4px 12px;
  background: var(--ba-messages-danger-dim);
  color: var(--ba-messages-danger);
  border: 1px solid var(--ba-messages-danger);
  border-radius: 6px;
  font-size: 12px;
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
}
.ba-v3-retry-btn:hover {
  background: color-mix(in srgb, var(--ba-messages-danger) 25%, transparent);
}

.ba-v3-msg-error {
  margin-top: 4px;
  font-size: 12px;
  color: var(--ba-messages-danger);
}

// 历史搜索跳转命中：警示色（status-warning）边框闪烁 2s（由 MessageList watch 写入 class）
.ba-v3-message.ba-v3-search-flash .ba-v3-bubble {
  animation: ba-v3-search-flash 2s ease-out;
}
@keyframes ba-v3-search-flash {
  0%,
  100% {
    box-shadow: 0 0 0 0 transparent;
  }
  15% {
    box-shadow: 0 0 0 4px color-mix(in srgb, var(--ba-messages-warn) 70%, transparent);
  }
  50% {
    box-shadow: 0 0 0 4px color-mix(in srgb, var(--ba-messages-warn) 30%, transparent);
  }
  80% {
    box-shadow: 0 0 0 2px color-mix(in srgb, var(--ba-messages-warn) 15%, transparent);
  }
}
@media (prefers-reduced-motion: reduce) {
  .ba-v3-message.ba-v3-search-flash .ba-v3-bubble {
    animation: none;
    outline: 2px solid color-mix(in srgb, var(--ba-messages-warn) 70%, transparent);
    outline-offset: 2px;
  }
}

// markdown 表格
.ba-v3-message-assistant :deep(table) {
  border-collapse: collapse;
  margin: 6px 0;
}
.ba-v3-message-assistant :deep(td),
.ba-v3-message-assistant :deep(th) {
  border: 1px solid var(--ba-sidebar-border);
  padding: 4px 8px;
  font-size: 13px;
}
.ba-v3-message-assistant :deep(p) {
  margin: 0 0 6px;
}
.ba-v3-message-assistant :deep(p:last-child) {
  margin-bottom: 0;
}

// 气泡层 wrapper：多选圆圈的定位锚。stretch 拉满根盒宽（平时根盒窄=等价；
// 多选时根盒全宽 → wrapper 左缘固定在容器 padding 处，圆圈 x 才能全消息同列）。
// 工具栏留根级 → wrapper 高度 = 气泡高度，圆圈 top:50% 即气泡垂直中部
.ba-v3-bubble-wrap {
  display: flex;
  flex-direction: column;
  align-items: flex-start; // assistant 气泡靠左（原由根盒 align-items 承担）
  align-self: stretch;
  position: relative;
}
.ba-v3-message-user .ba-v3-bubble-wrap {
  align-items: flex-end; // user 气泡靠右（wrapper 拉满时仍贴右缘，与原视觉等价）
}

// ============ 多选模式：微信桌面端风格 ============
// 多选时根盒全宽（解除 user 右对齐窄盒 → wrapper 拉满 → 圆圈 x 固定行左）；
// 根盒 max-width 解除后由气泡层接管限宽
.ba-v3-message.ba-v3-selecting {
  align-self: stretch;
  max-width: none;

  .ba-v3-bubble {
    max-width: 85%; // 相对全宽 wrapper，维持原最大宽度语义
  }
}

// 圆形复选框统一挂 wrapper 左侧（x = 容器 padding − 34px，user/assistant 同列，
// 与微信一致的左侧固定竖列）；top:50% 相对 wrapper（高=气泡高）→ 垂直居中于气泡本体。
// 未选中 = 灰边空心圆；选中 = 品牌色实心 + 白勾
.ba-v3-msg-check {
  position: absolute;
  top: 50%;
  transform: translateY(-50%);
  left: -34px;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  // 未选中圆边用 card-border（三预设均为低调灰；card-muted 在浅色预设下纯黑过重）
  border: 2px solid var(--ba-card-border);
  background: transparent;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: background 0.12s, border-color 0.12s;

  // 原生 checkbox 藏掉视觉（保留无障碍语义），勾选态由容器整体表达
  input {
    position: absolute;
    opacity: 0;
    width: 0;
    height: 0;
    margin: 0;
  }

  svg {
    width: 12px;
    height: 12px;
    // 跨主题恒定：三预设品牌色均为饱和深色，白勾统一（Fab.vue 盾牌白色同先例；
    // button-text 在浅色预设下为黑，蓝底黑勾对比差不可用）
    stroke: #fff;
    opacity: 0; // 未选中隐藏
    transition: opacity 0.12s;
  }

  &.checked {
    background: var(--ba-accent-brand, #3b82f6);
    border-color: var(--ba-accent-brand, #3b82f6);

    svg {
      opacity: 1;
    }
  }

  &:hover {
    border-color: var(--ba-accent-brand, #3b82f6);
  }
  &:focus-within {
    box-shadow: 0 0 0 2px var(--ba-brand-glow);
  }
}

// 多选模式：气泡本体可点击切换勾选（大命中区）
.ba-v3-selecting .ba-v3-bubble {
  cursor: pointer;
}

// 微信标志性效果：多选模式下未选中消息半透明变暗，选中消息恢复全亮度突出
.ba-v3-selecting .ba-v3-bubble {
  opacity: 0.55;
}
.ba-v3-message.ba-v3-msg-selected .ba-v3-bubble {
  opacity: 1;
}

// 微信多选：选中消息背景叠品牌色浅 tint（color-mix 相对各自气泡原底色混色，
// 三主题自动适配：深底→品牌色深底 / 白底→淡品牌色）
.ba-v3-message.ba-v3-msg-selected.ba-v3-message-user .ba-v3-bubble {
  background: color-mix(in srgb, var(--ba-accent-brand, #3b82f6) 16%, var(--ba-messages-user-bg));
}
.ba-v3-message.ba-v3-msg-selected.ba-v3-message-assistant .ba-v3-bubble {
  background: color-mix(in srgb, var(--ba-accent-brand, #3b82f6) 16%, var(--ba-messages-asst-bg));
}

// 多选时 assistant 工具栏贴行左（根盒全宽后 flex-end 会飘到行右、远离气泡）；
// user 工具栏保持 flex-end（全宽盒右缘 = 气泡右缘，位置不变）
.ba-v3-message-assistant.ba-v3-selecting .ba-v3-message-actions {
  align-self: flex-start;
}

// ============ hover 工具栏：复制 + 编辑 ============
// 默认透明，hover 气泡时淡入；align-self: flex-end 贴气泡右边
.ba-v3-message-actions {
  display: flex;
  gap: 4px;
  margin-top: 6px;
  opacity: 0;
  transition: opacity 0.15s ease;
  align-self: flex-end;
}
.ba-v3-message:hover .ba-v3-message-actions,
.ba-v3-message:focus-within .ba-v3-message-actions,
.ba-v3-message.is-roving-active .ba-v3-message-actions {
  opacity: 1;
}
// 编辑态时强制隐藏 hover 工具栏（保险，防 race）
.ba-v3-message-editing .ba-v3-message-actions {
  display: none;
}

// 键盘漫游高亮（ChatView ↑/↓）：气泡弱描边指示当前位置（鼠标靠 :hover 同款逻辑）
.ba-v3-message.is-roving-active .ba-v3-bubble {
  outline: 2px solid color-mix(in srgb, var(--ba-accent-brand, #3b82f6) 35%, transparent);
  outline-offset: 2px;
}

// 工具栏图标按钮
.ba-v3-msg-action-btn {
  background: transparent;
  border: none;
  padding: 4px;
  border-radius: 4px;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--ba-messages-action);
  transition: color 0.15s, background 0.15s;

  svg {
    width: 14px;
    height: 14px;
    fill: none;
    stroke: currentColor;
    stroke-width: 2;
    stroke-linecap: round;
    stroke-linejoin: round;
  }

  &:hover {
    color: var(--ba-messages-asst-text);
    background: var(--ba-messages-action-bg);
  }

  &:focus-visible {
    outline: 1px solid var(--ba-messages-link);
    outline-offset: 1px;
  }
}

// user 气泡内的按钮在 user_bg 渐变背景上 → 用 user 气泡文字色保证对比度
.ba-v3-message-user .ba-v3-msg-action-btn {
  color: var(--ba-messages-user-text);
  &:hover {
    color: var(--ba-messages-user-text);
    background: var(--ba-messages-action-bg);
  }
}

// ============ 编辑态 ============
.ba-v3-message-user-text {
  white-space: pre-wrap;
  word-break: break-word;
}

.ba-v3-message-edit-input {
  width: 100%;
  min-height: 60px;
  max-height: 240px;
  background: var(--ba-input-bg);
  border: 1px solid var(--ba-messages-link);
  border-radius: var(--ba-radius-sm);
  padding: 8px 10px;
  color: var(--ba-input-text);
  font: inherit;
  font-size: 14px;
  line-height: 1.5;
  resize: none;
  overflow-y: auto;
  transition: border-color 0.15s, box-shadow 0.15s;

  &:focus {
    outline: none;
    border-color: var(--ba-messages-link);
    box-shadow: 0 0 0 2px var(--ba-messages-link-dim);
  }
}

.ba-v3-message-edit-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 8px;
}

.ba-v3-msg-btn {
  padding: 5px 14px;
  border-radius: 4px;
  font-size: 12px;
  cursor: pointer;
  border: 1px solid transparent;
  transition: background 0.15s, border-color 0.15s, color 0.15s;
}

.ba-v3-msg-btn-cancel {
  background: transparent;
  border-color: var(--ba-messages-action-bg);
  color: var(--ba-messages-user-text);

  &:hover {
    background: var(--ba-messages-action-bg);
  }

  &:focus-visible {
    outline: 1px solid var(--ba-messages-link);
    outline-offset: 1px;
  }
}

.ba-v3-msg-btn-send {
  background: var(--ba-input-send-bg);
  color: var(--ba-input-send-text);

  &:hover:not(:disabled) {
    background: var(--ba-input-send-hover);
  }

  &:disabled {
    opacity: 0.4;
    cursor: not-allowed;
  }

  &:focus-visible {
    outline: 1px solid var(--ba-input-send-text);
    outline-offset: 1px;
  }
}
</style>
