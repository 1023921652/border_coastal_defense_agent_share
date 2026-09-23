// 思考过程折叠区：消费 ChatMessage.thinking / thinkingHistory（delta.thinking 协议）。
// 展开逻辑：流式中（status=streaming 且未收到 null 搬家信号）自动展开实时显示；
// thinkingDone 翻转后自动折叠；用户点击折叠头可手动切换（userToggled 覆盖自动行为，
// 组件 local state，不进 store——多选/导出等 store 消费方无感）。
<template>
  <div class="ba-v3-thinking">
    <button
      class="ba-v3-thinking-header"
      type="button"
      :aria-expanded="active"
      @click="toggle"
    >
      <!-- chevron（lucide chevron-right，展开时旋转 90°） -->
      <svg
        class="ba-v3-thinking-chevron"
        :class="{ open: active }"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
      >
        <polyline points="9 18 15 12 9 6"/>
      </svg>
      <!-- 思考标识图标（currentColor 跟随主题色） -->
      <svg
        class="ba-v3-thinking-icon"
        width="16"
        height="16"
        viewBox="0 0 16 16"
        fill="none"
        xmlns="http://www.w3.org/2000/svg"
        aria-hidden="true"
      >
        <path d="M8.00192 6.64454C8.75026 6.64454 9.35732 7.25169 9.35739 8.00001C9.35739 8.74838 8.7503 9.35548 8.00192 9.35548C7.25367 9.35533 6.64743 8.74829 6.64743 8.00001C6.6475 7.25178 7.25371 6.64468 8.00192 6.64454Z" fill="currentColor"></path>
        <path fill-rule="evenodd" clip-rule="evenodd" d="M9.97165 1.29981C11.5853 0.718916 13.271 0.642197 14.3144 1.68555C15.3577 2.72902 15.2811 4.41466 14.7002 6.02833C14.4707 6.66561 14.1504 7.32937 13.75 8.00001C14.1504 8.67062 14.4707 9.33444 14.7002 9.97169C15.2811 11.5854 15.3578 13.271 14.3144 14.3145C13.271 15.3579 11.5854 15.2811 9.97165 14.7002C9.3344 14.4708 8.67059 14.1505 7.99997 13.75C7.32933 14.1505 6.66558 14.4708 6.02829 14.7002C4.41461 15.2811 2.72899 15.3578 1.68552 14.3145C0.642155 13.271 0.71887 11.5854 1.29977 9.97169C1.52915 9.33454 1.84865 8.67049 2.24899 8.00001C1.84866 7.32953 1.52915 6.66544 1.29977 6.02833C0.718852 4.41459 0.64207 2.729 1.68552 1.68555C2.72897 0.642112 4.41456 0.718887 6.02829 1.29981C6.66541 1.52918 7.32949 1.8487 7.99997 2.24903C8.67045 1.84869 9.33451 1.52919 9.97165 1.29981ZM12.9404 9.2129C12.4391 9.893 11.8616 10.5681 11.2148 11.2149C10.568 11.8616 9.89296 12.4391 9.21286 12.9404C9.62532 13.1579 10.0271 13.338 10.4121 13.4766C11.9146 14.0174 12.9172 13.8738 13.3955 13.3955C13.8737 12.9173 14.0174 11.9146 13.4765 10.4121C13.3379 10.0271 13.1578 9.62535 12.9404 9.2129ZM3.05856 9.2129C2.84121 9.62523 2.66197 10.0272 2.52341 10.4121C1.98252 11.9146 2.12627 12.9172 2.60446 13.3955C3.08278 13.8737 4.08544 14.0174 5.58786 13.4766C5.97264 13.338 6.37389 13.1577 6.7861 12.9404C6.10624 12.4393 5.43168 11.8614 4.78513 11.2149C4.13823 10.5679 3.55992 9.89313 3.05856 9.2129ZM7.99899 3.792C7.23179 4.31419 6.45306 4.95512 5.70407 5.70411C4.95509 6.45309 4.31415 7.23184 3.79196 7.99903C4.3143 8.76666 4.95471 9.54653 5.70407 10.2959C6.45309 11.0449 7.23271 11.6848 7.99997 12.207C8.76725 11.6848 9.54683 11.0449 10.2959 10.2959C11.0449 9.54686 11.6848 8.76729 12.207 8.00001C11.6848 7.23275 11.0449 6.45312 10.2959 5.70411C9.5465 4.95475 8.76662 4.31434 7.99899 3.792ZM5.58786 2.52344C4.08533 1.98255 3.08272 2.12625 2.60446 2.6045C2.12621 3.08275 1.98252 4.08536 2.52341 5.5879C2.66189 5.97253 2.8414 6.37409 3.05856 6.78614C3.55983 6.10611 4.1384 5.43189 4.78513 4.78516C5.43186 4.13843 6.10606 3.55987 6.7861 3.0586C6.37405 2.84144 5.97249 2.66192 5.58786 2.52344ZM13.3955 2.6045C12.9172 2.12631 11.9146 1.98257 10.4121 2.52344C10.0272 2.66201 9.62519 2.84125 9.21286 3.0586C9.8931 3.55996 10.5679 4.13827 11.2148 4.78516C11.8614 5.43172 12.4392 6.10627 12.9404 6.78614C13.1577 6.37393 13.338 5.97267 13.4765 5.5879C14.0174 4.08549 13.8736 3.08281 13.3955 2.6045Z" fill="currentColor"></path>
      </svg>
      <span class="ba-v3-thinking-title" :class="{ shimmer: live }">{{ title }}</span>
    </button>
    <div v-show="active" class="ba-v3-thinking-body">
      <!-- tool 状态徽章堆叠：并行多 tool 一行一个；流式中 + 结束后都在折叠区内显示；
           刷新后从持久化恢复（仅 end/error 态，start 已被过滤为脏数据）。
           key 用 run_id（LangGraph 一次 tool 调用的唯一 id）；缺 run_id 时按 name 退化。 -->
      <TransitionGroup
        v-if="tools.length"
        name="ba-v3-tool"
        tag="div"
        class="ba-v3-thinking-tools"
      >
        <ToolStatusBadge
          v-for="s in tools"
          :key="s.run_id || s.name"
          :status="s"
        />
      </TransitionGroup>
      <!-- 已归档分段：一段 = 一次工具调用轮的原因说明 -->
      <p
        v-for="(seg, i) in history"
        :key="`seg-${i}`"
        class="ba-v3-thinking-seg"
      >{{ seg }}</p>
      <!-- 当前轮流式缓冲（打字机平滑显示中） -->
      <p v-if="current" class="ba-v3-thinking-seg">{{ current }}</p>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import type { ChatMessage } from '@/modules/chat/types'
import ToolStatusBadge from './ToolStatusBadge.vue'

const props = defineProps<{ msg: ChatMessage }>()

const history = computed(() => props.msg.thinkingHistory ?? [])
const tools = computed(() => props.msg.toolHistory ?? [])

// 流式进行中：status=streaming + 尚未收到 null 搬家信号（thinkingDone）
const live = computed(
  () => props.msg.status === 'streaming' && !props.msg.thinkingDone,
)

// ===== 打字机平滑显示（渲染层，store 的 msg.thinking 仍是完整目标文本）=====
// 根因：首段思考仅 1-2 句且模型输出快，多个 SSE chunk 在 1-2 个浏览器帧内
// 全部渲染完毕，视觉上无逐字流式感。此处按固定速率逐字释放渲染：
// - 每 30ms tick 释放 2 字（≈66 字/秒，阅读友好的打字观感）
// - 落后超 60 字时自适应加速（ceil(deficit/8)，约 240ms 追平），防长文永远追不完
// - 目标文本清零/缩短（'' 归档 / null 搬家信号清缓冲）时立即同步重置——
//   归档段在 thinkingHistory 完整显示（打字过程已看过），新段从头开始打
// - live 结束（折叠后手动展开回看）直接显示全文，不走打字机
// - immediate：挂载时 thinking 可能已有内容（时序竞态/恢复场景），从 0 开始追赶
// - 不受 prefers-reduced-motion 影响：内容呈现节奏非装饰动画（流光仍受其禁用）
const target = computed(() => props.msg.thinking ?? '')
const displayed = ref('')
let typerTimer: number | null = null

function tickTyper() {
  const t = target.value
  if (displayed.value.length >= t.length) {
    stopTyper()
    return
  }
  const deficit = t.length - displayed.value.length
  const step = deficit > 60 ? Math.ceil(deficit / 8) : 2
  displayed.value = t.slice(0, displayed.value.length + step)
}

function stopTyper() {
  if (typerTimer != null) {
    window.clearInterval(typerTimer)
    typerTimer = null
  }
}

watch(
  target,
  (t) => {
    // 目标不再以已显示内容为前缀 = 缓冲被清零重开新段 → 重置从头打
    if (!t.startsWith(displayed.value)) displayed.value = ''
    if (displayed.value.length < t.length && typerTimer == null) {
      typerTimer = window.setInterval(tickTyper, 30)
    }
  },
  { immediate: true },
)

onBeforeUnmount(stopTyper)

// 渲染文本：live 中走打字机；非 live（已折叠回看/中断兜底）直显完整缓冲
const current = computed(() =>
  live.value ? displayed.value : (props.msg.thinking ?? ''),
)

// 标题状态机：流式中「正在思考」；完成「已思考（用时 N 秒）」（秒级取整，
// 最小 1；elapsedMs 缺失为防御分支——后端 thinking_sent>0 守卫下 null 必有增量）
const title = computed(() => {
  if (live.value) return '正在思考'
  const ms = props.msg.thinkingElapsedMs
  if (ms == null) return '已思考'
  const secs = Math.max(1, Math.round(ms / 1000))
  return `已思考（用时 ${secs} 秒）`
})

// 自动展开：流式中恒展开（发送瞬间空态 + 徽章 + 思考文字立即可见）
const autoActive = computed(() => live.value)

// 用户手动切换后覆盖自动行为（如手动提前折叠，或完成后手动展开回看）
const userToggled = ref(false)
const userState = ref(false)
const active = computed(() => (userToggled.value ? userState.value : autoActive.value))

function toggle() {
  userState.value = !active.value
  userToggled.value = true
}
</script>

<style scoped lang="scss">
.ba-v3-thinking {
  margin-bottom: 8px;
  font-size: var(--ba-font-sm);
}

.ba-v3-thinking-header {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  line-height: 1.2; // 不继承气泡 1.7；行盒 ~14.4px 与 16px 图标光学居中对齐
  background: transparent;
  border: none;
  padding: 2px 6px;
  cursor: pointer;
  color: var(--ba-card-muted);
  font-size: inherit;
  border-radius: var(--ba-radius-sm);
  transition: color 0.15s, background 0.15s;

  &:hover {
    color: var(--ba-messages-asst-text);
    background: var(--ba-messages-action-bg);
  }

  &:focus-visible {
    outline: 1px solid var(--ba-messages-link);
    outline-offset: 1px;
  }
}

.ba-v3-thinking-chevron {
  width: 13px;
  height: 13px;
  flex: none;
  transition: transform 0.15s;

  &.open {
    transform: rotate(90deg);
  }
}

.ba-v3-thinking-title {
  user-select: none;

  // 流式中「正在思考」流光：光带从字上扫过（transform 动画走 GPU 合成层，
  // 规避 background-clip:text 渐变文字方案在部分浏览器不可见的兼容性问题）
  &.shimmer {
    position: relative;
    overflow: hidden;

    &::after {
      content: '';
      position: absolute;
      inset: 0;
      transform: translateX(-100%);
      opacity: 0.5;
      background: linear-gradient(
        100deg,
        transparent 30%,
        #fff 50%, // 流光跨主题恒定白色（提亮光效与主题无关，硬编码颜色禁令的约定例外）
        transparent 70%
      );
      animation: ba-v3-thinking-sweep 1.8s linear infinite;
    }
  }
}
@keyframes ba-v3-thinking-sweep {
  to {
    transform: translateX(100%);
  }
}
@media (prefers-reduced-motion: reduce) {
  .ba-v3-thinking-title.shimmer::after {
    display: none;
  }
}

.ba-v3-thinking-icon {
  width: 16px;
  height: 16px;
  flex: none;
}

.ba-v3-thinking-body {
  padding: 4px 10px;
  color: var(--ba-card-muted);
  line-height: 1.7;
  word-break: break-word;
  white-space: pre-wrap;
}

// tool 徽章堆叠（迁自 MessageItem 气泡顶部）：一行一个垂直堆叠，置于分段之上
.ba-v3-thinking-tools {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-bottom: 6px;
}

.ba-v3-thinking-seg {
  margin: 0;

  & + & {
    margin-top: 6px;
    padding-top: 6px;
    border-top: 1px dashed var(--ba-sidebar-border);
  }
}
</style>
