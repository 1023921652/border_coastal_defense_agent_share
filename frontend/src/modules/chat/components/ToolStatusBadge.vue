<template>
  <Transition name="ba-v3-tool" appear>
    <div
      v-if="status"
      class="ba-v3-tool-badge"
      :class="`state-${status.state}`"
      role="status"
      :aria-live="status.state === 'error' ? 'assertive' : 'polite'"
    >
      <span class="ba-v3-tool-dot" aria-hidden="true">{{ glyph }}</span>
      <span class="ba-v3-tool-label">
        {{ status.label }}
        <span v-if="status.state === 'start'" class="ba-v3-tool-dots" aria-hidden="true">
          <span class="dot d1">.</span><span class="dot d2">.</span><span class="dot d3">.</span>
        </span>
      </span>
      <span v-if="status.detail" class="ba-v3-tool-detail">：{{ status.detail }}</span>
    </div>
  </Transition>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import type { ToolStatus } from '@/modules/chat/types'

const props = defineProps<{ status?: ToolStatus }>()

// Claude Code spinner 帧：6 个 flower/asterisk 字符（来自 cli.js 逆向）
// 来源：Kyle Martinez 逆向文 / Alex Beals 分析
const FRAMES = ['·', '✻', '✽', '✶', '✳', '✢'] as const
// 振荡序列（Triangle wave）：·→✻→✽→✶→✳→✢→✳→✶→✽→✻→·...
// 非单向循环——给眼睛锚点，首末帧 · 在 SEQUENCE 两端各出现一次
const SEQUENCE = [0, 1, 2, 3, 4, 5, 4, 3, 2, 1] as const
const BASE_INTERVAL =250 // 中间帧间隔 ms
const EDGE_HOLD_MULT = 1.5 // 首末帧（·）hold 倍率，模拟 Claude Code 的 ease

const pos = ref(0) // SEQUENCE 索引
let timer: ReturnType<typeof setTimeout> | null = null

function next() {
  // 推进到下一帧；首末帧（SEQUENCE 值为 0 即字符 ·）hold 更久
  pos.value = (pos.value + 1) % SEQUENCE.length
  const isEdge = SEQUENCE[pos.value] === 0
  timer = setTimeout(next, BASE_INTERVAL * (isEdge ? EDGE_HOLD_MULT : 1))
}

function stop() {
  if (timer) {
    clearTimeout(timer)
    timer = null
  }
}

const reducedMotion =
  typeof window !== 'undefined' &&
  window.matchMedia('(prefers-reduced-motion: reduce)').matches

watch(
  () => props.status?.state,
  (state) => {
    stop()
    if (state === 'start' && !reducedMotion) {
      next()
    } else {
      // end / error / 无 status：停在 ✻（FRAMES 索引 1，最代表性字符）
      pos.value = 1
    }
  },
  { immediate: true },
)

onBeforeUnmount(stop)

const glyph = computed(() => FRAMES[SEQUENCE[pos.value] ?? 1])
</script>

<style scoped lang="scss">
// 无背景版本：纯文字行，状态切换靠颜色 + ✻ 字符帧切换
// start：跟随主题的助手气泡文字色，字符在 ·→✻→✽→✶→✳→✢ 之间振荡（JS 控制）+ 步进省略号
// end：绿 ✻ 静止 + 绿文字（0.3s color 过渡）
// error：红 ✻ 抖动 + 红文字 + detail
.ba-v3-tool-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: var(--ba-font-sm); // 与思考折叠框文字同字号（迁入折叠框后统一小字风格）
  font-weight: 500;
  // start：助手气泡文字色 token（token 化后深/浅主题均可读，不再依赖深底白字）
  color: var(--ba-messages-asst-text);
  transition: color 0.3s ease;

  &.state-end {
    // 绿色稳定（token 化后对比度由主题保证，深色主题下 WCAG AA 通过）
    // 走 messages.badge_success 专项（聊天气泡内徽章），不随全局 status 组联动
    color: var(--ba-messages-badge-success);
  }
  &.state-error {
    // 红色（token 化后对比度由主题保证）
    color: var(--ba-messages-danger);
  }
}

// ✻ 图标盒子：start 态由 JS 切换 textContent（FRAMES 振荡）、error 态抖动（0.4s ×2）
// 固定 width: 1em + text-align: center：防字符切换时左右抖动
// （Kyle Martinez 在 Cavalry 里也踩过——不同字形 advance width 不同）
.ba-v3-tool-dot {
  font-size: var(--ba-font-sm); // 与折叠框文字同字号
  line-height: 0;         // 字符行高归零，避免撑高行框
  display: inline-block;
  vertical-align: middle; // 配合父 flex align-items: center 上下居中
  text-align: center;     // 字符在固定盒内居中
  width: 1em;             // 固定盒宽，防 · 与 ✢ 宽度差异引发抖动
  .ba-v3-tool-badge.state-error & {
    animation: ba-v3-shake 0.4s ease-in-out 2;
  }
}

.ba-v3-tool-label {
  white-space: nowrap;
}
.ba-v3-tool-dots {
  display: inline-block;
  margin-left: 1px;
  .dot {
    display: inline-block;
    opacity: 0;
    animation: ba-v3-dot 1.4s steps(1, end) infinite;
  }
  .d1 {
    animation-delay: 0s;
  }
  .d2 {
    animation-delay: 0.2s;
  }
  .d3 {
    animation-delay: 0.4s;
  }
}

.ba-v3-tool-detail {
  color: currentColor;
  opacity: 0.8;
  font-size: var(--ba-font-sm);
}

@keyframes ba-v3-shake {
  0%,
  100% {
    transform: translateX(0);
  }
  25% {
    transform: translateX(-2px);
  }
  75% {
    transform: translateX(2px);
  }
}
@keyframes ba-v3-dot {
  0%,
  60%,
  100% {
    opacity: 0;
  }
  20%,
  40% {
    opacity: 1;
  }
}

// TransitionGroup 入场 / 离场（新 tool 加入 / 状态切换 DOM 复用）
.ba-v3-tool-enter-active {
  transition: all 0.3s cubic-bezier(0.34, 1.56, 0.64, 1);
}
.ba-v3-tool-enter-from {
  opacity: 0;
  transform: scale(0.6) translateY(-4px);
}
.ba-v3-tool-leave-active {
  transition: all 0.25s ease-in;
  position: absolute;
}
.ba-v3-tool-leave-to {
  opacity: 0;
  transform: scale(0.9);
}

@media (prefers-reduced-motion: reduce) {
  .ba-v3-tool-badge,
  .ba-v3-tool-dot,
  .ba-v3-tool-dots .dot,
  .ba-v3-tool-enter-active,
  .ba-v3-tool-leave-active {
    animation: none !important;
    transition: none !important;
  }
}
</style>
