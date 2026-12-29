<template>
  <div v-if="chat.isLoadingOlder" class="ba-v3-older-spinner">加载更早消息…</div>
  <template v-for="(msg, i) in chat.messages" :key="msg.id ?? msg.message_uuid ?? i">
    <div v-if="timeSeps[i]" class="ba-v3-time-sep">{{ timeSeps[i] }}</div>
    <!-- id/class 经 attrs 继承落到 MessageItem 根元素（单根组件）：
         ChatView 消息漫游（↑/↓）高亮与 scrollIntoView 定位锚 -->
    <MessageItem
      :id="`ba-v3-msg-${i}`"
      class="ba-v3-msg-row"
      :class="{ 'is-roving-active': i === props.rovingIndex }"
      :msg="msg"
      @open-image="(img) => emit('open-image', img)"
    />
  </template>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import MessageItem from './MessageItem.vue'
import { useChatStore } from '@/modules/chat/store'
import { shouldShowTimeSeparator } from '@/modules/chat/utils/formatTime'
import { registerShortcut } from '@/core/keyboard'

const props = defineProps<{
  /** ChatView 消息漫游当前索引；-1 = 未漫游 */
  rovingIndex?: number
}>()

const chat = useChatStore()
const emit = defineEmits<{ 'open-image': [img: string] }>()

/**
 * 每条消息对应的时间分隔符文本（null 表示不显示）。
 *
 * 算法：遍历 chat.messages，维护 lastShownTs（上一条**已显示**分隔符的消息 ts）。
 * 当 shouldShowTimeSeparator 返回非 null 时，更新 lastShownTs。
 *
 * 性能：computed 缓存，仅依赖 chat.messages 数组 + 各 msg.ts；流式追加 content
 * 变化不会触发重算（未访问 content）。O(n) 循环，n 通常 < 1000 可接受。
 */
const timeSeps = computed<(string | null)[]>(() => {
  let lastShownTs: number | undefined
  return chat.messages.map((msg) => {
    const text = shouldShowTimeSeparator(msg.ts, lastShownTs)
    if (text !== null && msg.ts !== undefined) {
      lastShownTs = msg.ts
    }
    return text
  })
})

// 注：streaming 占位期（首 chunk 前）不再拦截气泡——ThinkingBlock 空折叠框
// （「正在思考」+ 流光）即 loading 指示，发送瞬间挂载（旧 TypingIndicator 机制已移除）

// sticky-to-bottom：用户已在底部时才自动滚，向上滚则停（避免覆盖手动浏览历史）
const STICKY_THRESHOLD = 80  // px，距底小于此值视为"在底部"
// 上拉触发阈值：距顶小于此值视为"在顶部"，触发 loadOlderPage
const TOP_TRIGGER_PX = 50
const isStickyBottom = ref(true)
let scrollContainer: HTMLElement | null = null

function onScroll() {
  if (!scrollContainer) return
  const { scrollTop, scrollHeight, clientHeight } = scrollContainer
  isStickyBottom.value = scrollHeight - scrollTop - clientHeight < STICKY_THRESHOLD

  // 上拉触发：滚到顶 + 后端有更多 + 未在加载 + session 已初始化
  if (
    scrollTop < TOP_TRIGGER_PX &&
    chat.hasMore &&
    !chat.isLoadingOlder &&
    chat.sessionInitialized
  ) {
    void loadOlderWithAnchor()
  }
}

// 组件本地锁：length watch 靠它拦截上拉加载（store.isLoadingOlder 在 pre-flush
// watcher 执行前已被 loadOlderPage 的 finally 复位，读它不可靠）；兼防滚动事件重入
let loadingOlderLock = false

async function loadOlderWithAnchor() {
  const c = scrollContainer
  if (!c || loadingOlderLock) return
  loadingOlderLock = true
  try {
    const prevHeight = c.scrollHeight
    const prevScrollTop = c.scrollTop
    await chat.loadOlderPage()
    await nextTick()
    // 视觉锚点：把新增高度加回 scrollTop（用户当前看到的内容位置不动）。
    // scrollTo instant 一步到位：scrollTop 赋值会沿用 CSS scroll-behavior: smooth，
    // 平滑动画可能被后续渲染/用户操作打断停在中途
    c.scrollTo({ top: prevScrollTop + (c.scrollHeight - prevHeight), behavior: 'instant' })
  } finally {
    loadingOlderLock = false
  }
}

onMounted(() => {
  scrollContainer = document.querySelector('.ba-v3-messages')
  scrollContainer?.addEventListener('scroll', onScroll, { passive: true })
  // mount 时消息已就绪（登出再登录组件重建 / embed 复用）：立即滚底 + 补偿窗口
  if (chat.messages.length > 0) {
    scrollToBottomInstant()
    beginSettleWindow()
  }
})

onBeforeUnmount(() => {
  scrollContainer?.removeEventListener('scroll', onScroll)
  scrollContainer = null
  closeSettleWindow()
})

// 多选模式：Esc 退出多选。view 级（200）优先于 Panel Esc 链（100）——
// 多选中按 Esc 只退多选不切视图；非多选时 when=false 让权给 Esc 链。
// 编辑态的 Esc 由 Panel 链让权给 textarea 本地处理（见 Panel.vue onEscape）
const disposeSelectionEsc = registerShortcut({
  id: 'chat.exit-selection',
  combo: 'escape',
  kind: 'view',
  allowInInput: true,
  when: () => chat.selectionMode,
  handler: () => chat.exitSelection(),
})
onBeforeUnmount(() => {
  disposeSelectionEsc()
})

// 新消息 push：单发消息平滑滚底；批量恢复（登录恢复/导入/切会话）立即滚底 + 开高度补偿窗口
const BATCH_RESTORE_THRESHOLD = 5 // 一次增量 ≥5 视为批量恢复（单发 +1~2，恢复/导入/切会话 ≥30）
watch(
  () => chat.messages.length,
  (newLen, oldLen) => {
    // 上拉加载由 loadOlderWithAnchor 锚定位置：本地锁拦截（store.isLoadingOlder
    // 在 pre-flush watcher 执行前已被 finally 复位，读它不可靠——曾致上拉被拉到底）
    if (loadingOlderLock) return
    if (newLen - (oldLen ?? 0) >= BATCH_RESTORE_THRESHOLD) {
      void nextTick(() => {
        scrollToBottomInstant()
        beginSettleWindow()
      })
    } else {
      nextTick(scrollToBottom)
    }
  },
)

// 流式追加：仅在 sticky 时滚。getter 纳入 content / toolHistory（数量 + 末位状态）/
// thinking（折叠框内思考文字流式增长）/ thinkingHistory（归档分段改变高度）——
// 各流式分支（store onStreamChunk）只改各自字段，均需触发贴底。
// 用 instant 而非 scrollToBottom：'auto' 沿用容器 CSS smooth，平滑动画追赶的是
// 过期 scrollHeight 快照，内容持续长高永远差一截，滞后超 80px 后 sticky 翻 false
// 自动滚动彻底停止（新生成文字被输入框挡住的根因）
watch(
  () => {
    const last = chat.messages[chat.messages.length - 1]
    const tools = last?.toolHistory
    return [
      last?.content,
      tools?.length,
      tools && tools.length > 0 ? tools[tools.length - 1].state : undefined,
      last?.thinking,
      last?.thinkingHistory?.length,
    ] as const
  },
  () => {
    if (isStickyBottom.value) nextTick(scrollToBottomInstant)
  },
)

// 流式结束定位：streamingIndex ≥0 → -1 即一轮收尾（成功/中断/失败 finally 统一
// 置 -1，语音 _endVoiceTurn 同）。oldVal 即本轮 assistant 占位索引——isProcessing
// 互斥保证流式期间无新消息插入，索引不漂移；abort-空占位/登出清空时消息已被
// splice/清空，取不到自然 no-op。仅在 sticky（用户全程贴底跟随）时定位，
// 上滚翻历史不劫持滚动；失败/中断（有内容）同样定位保持行为一致。
watch(
  () => chat.streamingIndex,
  (newVal, oldVal) => {
    if (newVal !== -1 || oldVal === undefined || oldVal < 0) return
    if (!isStickyBottom.value) return
    const finished = chat.messages[oldVal]
    if (!finished || finished.role !== 'assistant') return
    void nextTick(() => {
      const container = document.querySelector('.ba-v3-messages')
      if (!container) return
      const idStr = String(finished.id ?? finished.message_uuid ?? '')
      const el = container.querySelector<HTMLElement>(
        `[data-msg-id="${CSS.escape(idStr)}"]`,
      )
      // 正常收尾后 ThinkingBlock 自动折叠收缩气泡底部——元素顶部位置不受影响，
      // nextTick 后折叠已应用，定位稳定
      el?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    })
  },
)

// 历史搜索跳转触发：滚动到目标 + flash 闪烁 + 重置 sticky（防流式追加打断）
watch(
  () => chat.highlightedMessageId,
  async (id) => {
    if (id === null) return
    // 立刻关掉 sticky-to-bottom：否则正在进行的流式回答会把视图拽回底部
    isStickyBottom.value = false

    // 等待 DOM 更新（ensureMessageLoaded 已写入 store，但 Vue render 异步）
    await nextTick()
    const container = document.querySelector('.ba-v3-messages')
    if (!container) return
    const idStr = String(id)
    // CSS.escape 防 message_uuid 含特殊字符破坏选择器
    const selector = `[data-msg-id="${CSS.escape(idStr)}"]`
    const el = container.querySelector<HTMLElement>(selector)
    if (!el) {
      console.warn('[MessageList] highlight target not found in DOM:', idStr)
      return
    }
    el.scrollIntoView({ behavior: 'smooth', block: 'center' })
    el.classList.add('ba-v3-search-flash')
    setTimeout(() => el.classList.remove('ba-v3-search-flash'), 2000)
  },
)

function scrollToBottom() {
  const el = document.querySelector('.ba-v3-messages')
  el?.scrollTo({ top: el.scrollHeight, behavior: 'auto' })
}

// 批量恢复场景的立即滚底：'instant' 绕过容器 CSS scroll-behavior: smooth
// （'auto' 会沿用平滑滚动，目标是调用瞬间的 scrollHeight 快照，内容继续长高就落在中部）
function scrollToBottomInstant() {
  const el = document.querySelector('.ba-v3-messages')
  el?.scrollTo({ top: el.scrollHeight, behavior: 'instant' })
}

// ===== 高度补偿窗口（settle window）=====
// 恢复后图片 displayImages 异步 resolve、markdown/hljs 渐进渲染会持续撑高内容，
// 把已滚到底的视口顶离底部。窗口期内用 ResizeObserver 监听每条消息（容器直接
// 子元素）的高度变化持续贴底；高度稳定 idle 或硬超时后关窗，用户上滚立即关。
const SETTLE_IDLE_MS = 600
const SETTLE_MAX_MS = 4000 // 慢网络图片下载兜底上限
let settling = false
let settleTimer: number | null = null
let settleMaxTimer: number | null = null
let settleRO: ResizeObserver | null = null

function closeSettleWindow() {
  settling = false
  if (settleTimer !== null) {
    window.clearTimeout(settleTimer)
    settleTimer = null
  }
  if (settleMaxTimer !== null) {
    window.clearTimeout(settleMaxTimer)
    settleMaxTimer = null
  }
  settleRO?.disconnect()
  settleRO = null
}

function beginSettleWindow() {
  closeSettleWindow() // 幂等：mount 兜底与 watch 批量恢复同帧先后触发时先清旧
  if (typeof ResizeObserver === 'undefined') return // 老环境降级：仅保留一次性 instant 滚
  const container = document.querySelector('.ba-v3-messages')
  if (!container) return
  try {
    settling = true
    settleRO = new ResizeObserver(() => {
      if (!settling) return
      // 用户在补偿期主动上滚：立即关窗尊重浏览意图
      if (!isStickyBottom.value) {
        closeSettleWindow()
        return
      }
      scrollToBottomInstant()
      if (settleTimer !== null) window.clearTimeout(settleTimer)
      settleTimer = window.setTimeout(closeSettleWindow, SETTLE_IDLE_MS)
    })
    // 逐个观察容器直接子元素（消息条/时间分隔线）：容器自身 size 不随内容变，
    // 观察容器无效；scrollTo 改 scrollTop 不改子元素 size，无反馈循环
    Array.from(container.children).forEach((el) => settleRO?.observe(el))
    settleTimer = window.setTimeout(closeSettleWindow, SETTLE_IDLE_MS)
    settleMaxTimer = window.setTimeout(closeSettleWindow, SETTLE_MAX_MS)
  } catch {
    closeSettleWindow()
  }
}

defineExpose({ scrollToBottom })
</script>

<style scoped lang="scss">
// 流式结束定位 block:'start' 的呼吸空间：scroll-margin 只影响 scrollIntoView
// 对齐不影响布局；搜索跳转 block:'center' 受 8px 影响可忽略
.ba-v3-msg-row {
  scroll-margin-top: 8px;
}

.ba-v3-older-spinner {
  text-align: center;
  padding: 8px;
  color: var(--ba-sidebar-muted, #94a3b8);
  font-size: 12px;
}

// 时间分隔符：消息间居中、灰色、不可选（微信风格）
.ba-v3-time-sep {
  align-self: center;
  margin: 10px 0 4px;
  padding: 2px 8px;
  font-size: 12px;
  color: var(--ba-sidebar-muted);
  // 药丸底 = 正文文字色 8% 透明（原黑叠底在浅色主题下会变成深灰药丸且与 muted 文字低对比）
  background: color-mix(in srgb, var(--ba-messages-asst-text) 8%, transparent);
  border-radius: 4px;
  user-select: none;
  letter-spacing: 0.3px;
  pointer-events: none; // 不拦截点击，方便用户操作消息
}
</style>
