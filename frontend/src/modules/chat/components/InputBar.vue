<template>
  <div ref="inputAreaRef" class="ba-v3-input-area" :class="{ 'is-resizing': dragging }">
    <!-- 高度拖拽手柄：微信桌面端同款（输入区上边缘上下拖调高度）。
         右下角被发送按钮占用，textarea 原生 resize 手柄不可用，故自实现 -->
    <div
      class="ba-v3-resize-handle"
      role="separator"
      aria-orientation="horizontal"
      aria-label="调整输入区高度"
      tabindex="0"
      @pointerdown="onResizeStart"
      @pointermove="onResizeMove"
      @pointerup="onResizeEnd"
      @pointercancel="onResizeEnd"
      @keydown="onResizeKeydown"
    />

    <!-- 图片预览条 -->
    <div v-if="pendingImages.length" class="ba-v3-image-preview" style="display: flex">
      <div v-for="(img, i) in pendingImages" :key="i" class="ba-v3-preview-item">
        <img :src="img.startsWith('data:') ? img : `data:image/jpeg;base64,${img}`" />
        <button class="ba-v3-preview-remove" @click="removeImage(i)">×</button>
      </div>
    </div>

    <!-- 实时语音字幕条：ASR partial 实时刷新；语音会话中可见。
         播报/思考中额外提供「手动打断」按钮（ASR/AEC 失败时的确定性兜底） -->
    <div v-if="chat.isVoiceActive" class="ba-v3-voice-strip">
      <span class="ba-v3-voice-badge" :data-state="chat.voiceStatus" aria-hidden="true">
        {{ voiceBadgeGlyph }}
      </span>
      <span class="ba-v3-voice-state-label">{{ voiceStateLabel }}</span>
      <span class="ba-v3-voice-partial" aria-live="polite">{{ chat.voicePartialText || '请说话…' }}</span>
      <button
        v-if="chat.voiceStatus === 'speaking' || chat.voiceStatus === 'thinking'"
        class="ba-v3-voice-interrupt"
        :title="voiceInterruptLabel"
        :aria-label="voiceInterruptLabel"
        @click="chat.interruptVoicePlayback()"
      >
        {{ voiceInterruptLabel }}
      </button>
    </div>

    <!-- 多行输入主体：高度由容器（拖拽）决定，内容超出内部滚动（微信行为，不自动长高） -->
    <textarea
      v-model="text"
      class="ba-v3-input"
      aria-label="聊天输入框"
      :disabled="chat.isVoiceActive"
      :placeholder="chat.isVoiceActive ? '语音对话进行中…' : undefined"
      @keydown="onInputKeydown"
      @input="historyCursor = -1"
    />

    <!-- 底部工具行：3 个工具图标靠左，发送按钮在最右（输入区右下角，微信布局） -->
    <div class="ba-v3-input-toolbar">
      <button
        class="ba-v3-btn-icon ba-v3-btn-attach"
        title="上传图片"
        aria-label="上传图片"
        @click="triggerImagePicker"
      >
        <svg class="ba-v3-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
          <rect x="3" y="3" width="18" height="18" rx="2" ry="2" />
          <circle cx="9" cy="9" r="2" />
          <path d="m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21" />
        </svg>
      </button>
      <button
        class="ba-v3-btn-icon ba-v3-btn-attach"
        title="文档解析和上传"
        aria-label="文档解析和上传"
        @click="triggerKbPicker"
      >
        <svg class="ba-v3-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
          <path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z" />
          <path d="M14 2v4a2 2 0 0 0 2 2h4" />
          <path d="M10 9H8" />
          <path d="M16 13H8" />
          <path d="M16 17H8" />
        </svg>
      </button>
      <button
        class="ba-v3-btn-icon ba-v3-btn-voice"
        :class="{ 'ba-v3-recording': chat.isVoiceActive }"
        :title="chat.isVoiceActive ? '结束语音对话' : '实时语音对话'"
        :aria-label="chat.isVoiceActive ? '结束语音对话' : '开始实时语音对话'"
        :aria-pressed="chat.isVoiceActive"
        @click="toggleVoice"
      >
        <svg class="ba-v3-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
          <path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z" />
          <path d="M19 10v2a7 7 0 0 1-14 0v-2" />
          <line x1="12" x2="12" y1="19" y2="22" />
        </svg>
      </button>

      <button
        class="ba-v3-btn-send"
        :disabled="(!canSend && !chat.isProcessing) || chat.isVoiceActive"
        :aria-label="chat.isProcessing ? '停止生成' : '发送消息'"
        @click="onSend"
      >
        <svg
          v-if="chat.isProcessing"
          class="ba-v3-icon ba-v3-icon-square ba-v3-send-stop-icon"
          viewBox="0 0 24 24"
          aria-hidden="true"
          focusable="false"
        >
          <rect x="5" y="5" width="14" height="14" rx="1" />
        </svg>
        <span>{{ chat.isProcessing ? '停止' : '发送' }}</span>
      </button>
    </div>

    <input
      ref="fileInputRef"
      type="file"
      accept="image/*"
      multiple
      hidden
      @change="onPickImages"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { useChatStore } from '@/modules/chat/store'
import { validateImage, readFileAsBase64 } from '@/modules/chat/composables/useFileUpload'
import { captureVisibleViewport, shouldTriggerScreenshot } from '@/modules/chat/composables/useScreenshot'
import { useNotify } from '@/core/notify'
import { isComposing } from '@/core/keyboard'

// 打开文档解析弹窗由 app 壳接线（chat 域禁止 import knowledge 域 store）
const props = defineProps<{ onOpenParser?: () => void }>()

const chat = useChatStore()
const notify = useNotify()

const text = ref('')
const pendingImages = ref<string[]>([])
const fileInputRef = ref<HTMLInputElement | null>(null)

// ===== 已发送消息历史（输入为空时 ↑ 召回，shell 式翻阅）=====
// 本地 ring buffer：仅存发送的文本消息，最多 20 条（新 → 旧）；
// 与最近一条相同不重复入列；会话内存态，不持久化
const sentHistory = ref<string[]>([])
const HISTORY_MAX = 20
// -1 = 未在召回态；0..n-1 = 正在浏览的历史下标。程序赋值不触发 @input，
// 用户手动编辑（@input）即退出召回态
let historyCursor = -1

function pushSentHistory(content: string): void {
  const c = content.trim()
  if (!c || sentHistory.value[0] === c) return
  sentHistory.value.unshift(c)
  if (sentHistory.value.length > HISTORY_MAX) sentHistory.value.length = HISTORY_MAX
}

// delta 1 = ↑ 向旧翻 / -1 = ↓ 向新翻；越过最新一条退出召回态并清空输入
function recallHistory(delta: 1 | -1): void {
  const h = sentHistory.value
  if (!h.length) return
  if (delta === 1) {
    if (historyCursor < h.length - 1) {
      historyCursor++
      text.value = h[historyCursor]!
    }
  } else if (historyCursor > 0) {
    historyCursor--
    text.value = h[historyCursor]!
  } else {
    historyCursor = -1
    text.value = ''
  }
}

// 手动接管 keydown：原 @keydown.enter.exact.prevent 在中文输入法选词时会把
// IME 确认键当发送（isComposing 守卫修复）；顺带承载 ↑/↓ 历史召回
function onInputKeydown(e: KeyboardEvent) {
  const bare = !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey
  if (e.key === 'Enter' && bare) {
    // IME 组合中的 Enter 属于输入法（选词/候选确认），不发送
    if (isComposing(e)) return
    e.preventDefault()
    void onSend()
    return
  }
  // 输入为空或已在召回态时 ↑ 向旧翻（召回后输入非空，须凭游标继续翻阅）；
  // 手动键入的新文本经 @input 重置游标，↑ 即恢复光标移动语义不劫持
  if (e.key === 'ArrowUp' && (!text.value || historyCursor >= 0) && bare && !isComposing(e)) {
    e.preventDefault()
    recallHistory(1)
  } else if (e.key === 'ArrowDown' && historyCursor >= 0 && bare && !isComposing(e)) {
    e.preventDefault()
    recallHistory(-1)
  }
}

// ============ 输入区高度拖拽（微信桌面端交互） ============
const inputAreaRef = ref<HTMLElement | null>(null)
const dragging = ref(false)
const dragStart = reactive({ y: 0, h: 0 })
// 下限保证工具行 + 约两行输入可见；上限防挤没消息区（UMD 嵌入场景容器可能较矮，固定 px 最稳）
const MIN_INPUT_AREA_H = 128
const MAX_INPUT_AREA_H = 320

function clampHeight(h: number): number {
  return Math.round(Math.min(MAX_INPUT_AREA_H, Math.max(MIN_INPUT_AREA_H, h)))
}

function onResizeStart(e: PointerEvent) {
  // 仅主键/触摸起拖（右键与其它鼠标键不触发）
  if (e.button !== 0) return
  const el = inputAreaRef.value
  if (!el) return
  dragStart.y = e.clientY
  dragStart.h = el.offsetHeight || MIN_INPUT_AREA_H
  dragging.value = true
  // pointer capture：指针移出元素/窗口仍持续收到 move/up，事件不丢
  ;(e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId)
}

function onResizeMove(e: PointerEvent) {
  if (!dragging.value) return
  const el = inputAreaRef.value
  if (!el) return
  // 向上拖（clientY 减小）= 增高
  const next = dragStart.h + (dragStart.y - e.clientY)
  el.style.height = `${clampHeight(next)}px`
}

function onResizeEnd(e: PointerEvent) {
  if (!dragging.value) return
  dragging.value = false
  ;(e.currentTarget as HTMLElement)?.releasePointerCapture?.(e.pointerId)
}

// a11y：键盘调整高度（ArrowUp/Down 步进 16px，Home/End 跳边界）
function onResizeKeydown(e: KeyboardEvent) {
  const el = inputAreaRef.value
  if (!el) return
  const cur = el.offsetHeight || MIN_INPUT_AREA_H
  let next: number
  switch (e.key) {
    case 'ArrowUp': next = cur + 16; break
    case 'ArrowDown': next = cur - 16; break
    case 'Home': next = MIN_INPUT_AREA_H; break
    case 'End': next = MAX_INPUT_AREA_H; break
    default: return
  }
  e.preventDefault()
  el.style.height = `${clampHeight(next)}px`
}

const canSend = computed(() => !!text.value.trim() || pendingImages.value.length > 0)

// ============ 实时语音会话（按钮二态：开启 / 结束） ============
// 状态徽标：聆听● info / 思考◐ warning / 播报▶ success（零新增 token）
const voiceBadgeGlyph = computed(() => {
  switch (chat.voiceStatus) {
    case 'listening': return '●'
    case 'thinking': return '◐'
    case 'speaking': return '▶'
    default: return '●'
  }
})
const voiceStateLabel = computed(() => {
  switch (chat.voiceStatus) {
    case 'listening': return '聆听中'
    case 'thinking': return '思考中'
    case 'speaking': return '播报中'
    case 'connecting': return '连接中'
    default: return ''
  }
})
// 手动打断按钮文案：播报中=停止播报 / 思考中=停止回答
const voiceInterruptLabel = computed(() =>
  chat.voiceStatus === 'thinking' ? '停止回答' : '停止播报',
)

async function toggleVoice() {
  if (chat.isVoiceActive) {
    chat.stopVoiceSession()
    return
  }
  if (chat.isProcessing) return
  try {
    await chat.startVoiceSession()
  } catch (e) {
    notify.error(e instanceof Error ? e.message : '麦克风不可用', { category: 'system', code: 'system.voice.mic_unavailable' })
  }
}

async function onSend() {
  // 流式中点击 = 停止：abort 上移到按钮级（原先只绑在 12px 图标上，按钮主体是死区）
  if (chat.isProcessing) {
    chat.abort()
    return
  }
  if (!canSend.value || chat.isVoiceActive) return

  if (shouldTriggerScreenshot(text.value)) {
    const shot = await captureVisibleViewport()
    if (shot) {
      pendingImages.value.push(shot)
      notify.success('已附加当前面板截图', { category: 'system', code: 'system.screenshot.attached' })
    }
  }

  const images = [...pendingImages.value]
  const content = text.value
  pushSentHistory(content)
  text.value = ''
  historyCursor = -1
  pendingImages.value = []
  await chat.sendStream(content, images)
}

function triggerImagePicker() {
  fileInputRef.value?.click()
}

function triggerKbPicker() {
  props.onOpenParser?.()
}

async function onPickImages(e: Event) {
  const files = Array.from((e.target as HTMLInputElement).files || [])
  for (const f of files) {
    const err = validateImage(f)
    if (err) {
      notify.warning(err.message, { category: 'system', code: 'system.upload.invalid_image' })
      continue
    }
    const { base64 } = await readFileAsBase64(f)
    pendingImages.value.push(`data:${f.type};base64,${base64}`)
  }
  ;(e.target as HTMLInputElement).value = ''
}

function removeImage(i: number) {
  pendingImages.value.splice(i, 1)
}
</script>

<style scoped lang="scss">
// 微信桌面端风格输入区：悬浮卡片 + 顶部拖拽手柄 + 多行 textarea 主体 + 底部工具行
.ba-v3-input-area {
  position: relative;
  display: flex;
  flex-direction: column;
  padding: 10px 14px;
  // 微信 4.x 悬浮卡片：左/右与侧边栏及面板右缘、底与面板底边框留距，四周露出页面背景
  margin: 0 12px 12px;
  // 四周边框替代原 border-top 通栏分隔线
  border: 1px solid var(--ba-input-border);
  border-radius: var(--ba-radius-md);
  background: var(--ba-input-bg);
  flex-shrink: 0;
  // 与 JS clamp 双保险：即使 inline height 越界也不挤没消息区
  max-height: 320px;
}

// 拖拽中：禁选中文本 + 全区 ns-resize 光标
.ba-v3-input-area.is-resizing {
  user-select: none;
  cursor: ns-resize;
}

// 顶部拖拽手柄：贴输入区上边缘（不可见热区，仅光标变 ns-resize 提示可拖）
.ba-v3-resize-handle {
  position: absolute;
  top: -3px;
  left: 0;
  right: 0;
  height: 6px;
  z-index: 1;
  cursor: ns-resize;
  // 触屏拖拽时阻止页面滚动（pointer events 生效前提）
  touch-action: none;

  // a11y：键盘焦点可见（品牌色保底，不随输入焦点高亮透明化）
  &:focus-visible {
    outline: 2px solid var(--ba-accent-brand);
    outline-offset: 1px;
  }
}

.ba-v3-image-preview {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-bottom: 8px;
  flex-shrink: 0;
}

// ============ 实时语音字幕条（聆听/思考/播报 + ASR partial） ============
.ba-v3-voice-strip {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
  padding: 6px 10px;
  flex-shrink: 0;
  border-radius: var(--ba-radius-sm);
  background: var(--ba-input-icon-hover-bg);
}

// 状态徽标：聆听● info / 思考◐ warning / 播报▶ success（data-state 染色，零新增 token）
.ba-v3-voice-badge {
  font-size: 12px;
  line-height: 1;

  &[data-state='listening'],
  &[data-state='connecting'] {
    color: var(--ba-status-info);
  }

  &[data-state='thinking'] {
    color: var(--ba-status-warning);
  }

  &[data-state='speaking'] {
    color: var(--ba-status-success);
  }
}

.ba-v3-voice-state-label {
  font-size: 12px;
  // 次要说明文字：input-icon 是既有的输入区次级色 token
  color: var(--ba-input-icon);
  white-space: nowrap;
}

.ba-v3-voice-partial {
  flex: 1;
  min-width: 0;
  font-size: 13px;
  color: var(--ba-input-text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

// 手动打断按钮：字幕条右端小胶囊（播报/思考中显示）；销毁性操作走 error 色系
.ba-v3-voice-interrupt {
  flex-shrink: 0;
  height: 22px;
  padding: 0 10px;
  border: 1px solid color-mix(in srgb, var(--ba-status-error, #e5484d) 55%, transparent);
  border-radius: var(--ba-radius-pill);
  background: transparent;
  color: var(--ba-status-error, #e5484d);
  font-size: 12px;
  line-height: 20px;
  cursor: pointer;
  transition: background 0.2s;
}

.ba-v3-voice-interrupt:hover {
  background: color-mix(in srgb, var(--ba-status-error, #e5484d) 12%, transparent);
}

// a11y：键盘焦点可见（与工具行按钮同款）
.ba-v3-voice-interrupt:focus-visible {
  outline: 2px solid var(--ba-accent-brand);
  outline-offset: 2px;
}

.ba-v3-preview-item {
  position: relative;
  width: 48px;
  height: 48px;
  border-radius: var(--ba-radius-sm);
  overflow: hidden;
  border: 1px solid var(--ba-input-border);
}

.ba-v3-preview-item img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.ba-v3-preview-remove {
  position: absolute;
  top: -2px;
  right: -2px;
  width: 18px;
  height: 18px;
  // 黑底浮于缩略图之上：与主题无关（任何主题下的图片上都可读），保留硬编码
  background: rgba(0, 0, 0, 0.7);
  // 黑底上固定白字（跨主题豁免），hover 底换成图标悬浮色（仍深底白字可读）
  color: #fff;
  border-radius: 50%;
  font-size: 11px;
  text-align: center;
  line-height: 18px;
  cursor: pointer;
  border: none;
  padding: 0;
}

.ba-v3-preview-remove:hover {
  background: var(--ba-input-icon-hover);
}

// 底部工具行：图标靠左，发送按钮（margin-left:auto）沉到最右
.ba-v3-input-toolbar {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 6px;
  flex-shrink: 0;
}

// SVG 图标通用样式：lucide-style 线条矢量
// stroke=currentColor 让图标颜色跟随按钮 color，hover/recording 自动联动
.ba-v3-icon {
  width: 18px;
  height: 18px;
  fill: none;
  stroke: currentColor;
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
  flex-shrink: 0;
  display: block;
  transition: stroke 0.2s;
}

// abort 图标用 fill 而非 stroke：破坏性操作更醒目
.ba-v3-icon-square {
  fill: currentColor;
  stroke: none;
}

.ba-v3-btn-icon.ba-v3-btn-attach,
.ba-v3-btn-icon.ba-v3-btn-voice {
  width: 36px;
  height: 36px;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: 10px;
  transition: background 0.2s, color 0.2s;
  flex-shrink: 0;
  background: none;
  border: none;
  color: var(--ba-input-icon);
  cursor: pointer;
}

// 图标按钮 hover 统一：图标悬浮色 + 图标悬浮底色（附件/语音/后续新增图标同构）
.ba-v3-btn-attach:hover,
.ba-v3-btn-voice:hover {
  background: var(--ba-input-icon-hover-bg);
  color: var(--ba-input-icon-hover);
}

.ba-v3-btn-voice.ba-v3-recording {
  background: color-mix(in srgb, var(--ba-input-icon-hover) 18%, transparent);
  border-color: color-mix(in srgb, var(--ba-input-icon-hover) 28%, transparent);
  color: var(--ba-input-icon-hover);
  animation: ba-v3-record-pulse 1.2s ease-in-out infinite;
}

@keyframes ba-v3-record-pulse {
  0%, 100% {
    box-shadow: 0 0 0 0 color-mix(in srgb, var(--ba-input-icon-hover) 25%, transparent);
  }
  50% {
    box-shadow: 0 0 0 8px transparent;
  }
}

.ba-v3-input {
  flex: 1;
  width: 100%;
  // 透明融入容器面板（微信整体感）；文字/占位符 token 不变
  background: transparent;
  border: none;
  // 左内边距 9px：文字与工具行图标视觉左缘对齐（36px 按钮内 18px 图标居中偏移）
  padding: 6px 4px 6px 9px;
  color: var(--ba-input-text);
  font-size: 15px;
  resize: none;
  outline: none;
  min-height: 60px;
  // 微信行为：内容超出内部滚动，不自动长高（高度由容器拖拽决定）
  overflow-y: auto;
  font-family: inherit;
  line-height: 1.5;
}

.ba-v3-input::placeholder {
  color: var(--ba-input-placeholder);
}

// 微信桌面端风格发送按钮：品牌色胶囊 + 白字「发送」
.ba-v3-btn-send {
  height: 28px;
  padding: 0 18px;
  // 沉到工具行最右（输入区右下角，微信布局）
  margin-left: auto;
  border-radius: var(--ba-radius-pill);
  // 发送按钮走 input.send_* 专项（与气泡编辑确认按钮同一「发送」语义），不随全局按钮组联动
  background: linear-gradient(135deg, var(--ba-input-send-bg) 0%, var(--ba-input-send-hover) 100%);
  color: var(--ba-input-send-text);
  font-size: 13px;
  border: none;
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  flex-shrink: 0;
  transition: filter 0.2s;
}

// 停止态小方块图标（「停止」文字旁，12px）
.ba-v3-send-stop-icon {
  width: 12px;
  height: 12px;
}

// 微信风格：hover/active 无形变，仅整体加深。
// 用 filter 而非换 background：渐变（background-image）不可插值，与实色互切会闪烁
.ba-v3-btn-send:hover:not(:disabled) {
  filter: brightness(0.9);
}

.ba-v3-btn-send:active {
  filter: brightness(0.8);
}

.ba-v3-btn-send:disabled {
  background: var(--ba-input-icon);
  cursor: not-allowed;
  opacity: 0.5;
}

// a11y：键盘焦点可见（品牌色保底，不随输入焦点高亮透明化）
.ba-v3-btn-icon:focus-visible,
.ba-v3-btn-send:focus-visible {
  outline: 2px solid var(--ba-accent-brand);
  outline-offset: 2px;
}

// a11y：减少动效偏好
@media (prefers-reduced-motion: reduce) {
  .ba-v3-btn-voice.ba-v3-recording {
    animation: none;
  }
}
</style>
