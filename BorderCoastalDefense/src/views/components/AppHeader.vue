<script setup lang="ts">
// 顶栏：徽标 + 平台名 + 实时时钟 + 服务状态点 + 智能助手入口 + 值班员
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { ChatDotRound, User } from '@element-plus/icons-vue'

const props = defineProps<{
  /** 后端服务是否可达（silentAuth 状态驱动） */
  serviceOk: boolean
  /** 智能助手 SDK 是否就绪（决定「智能助手」按钮可用性） */
  assistantReady: boolean
}>()

const emit = defineEmits<{ 'open-assistant': [] }>()

// 实时时钟（北京墙上时间，走秒）
const now = ref(new Date())
let timer: number | undefined

onMounted(() => {
  timer = window.setInterval(() => {
    now.value = new Date()
  }, 1000)
})
onUnmounted(() => window.clearInterval(timer))

const clock = computed(() => {
  const d = now.value
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
})

const weekday = computed(() => `星期${'日一二三四五六'[now.value.getDay()]}`)
</script>

<template>
  <header class="bcd-header">
    <div class="bcd-header-brand">
      <!-- 锚形徽标（SVG 内联，寓意海防） -->
      <svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor"
        stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <circle cx="12" cy="4.5" r="2.2" />
        <line x1="12" y1="6.7" x2="12" y2="17" />
        <line x1="8.5" y1="9" x2="15.5" y2="9" />
        <path d="M4 14a8 8 0 0 0 16 0" />
        <line x1="12" y1="17" x2="9.5" y2="21" />
        <line x1="12" y1="17" x2="14.5" y2="21" />
      </svg>
      <h1 class="bcd-header-title">边海防智能指控平台</h1>
      <span class="bcd-header-sub">BORDER &amp; COASTAL DEFENSE C2</span>
    </div>

    <div class="bcd-header-right">
      <span class="bcd-clock" aria-label="当前时间">{{ clock }} {{ weekday }}</span>

      <span class="bcd-svc" :class="serviceOk ? 'ok' : 'down'"
        :title="serviceOk ? '后端服务在线' : '后端服务不可达，正在自动恢复'">
        <i class="bcd-dot" />
        {{ serviceOk ? '服务在线' : '服务离线' }}
      </span>

      <el-button size="small" type="primary" :disabled="!assistantReady"
        :icon="ChatDotRound" class="bcd-assistant-btn"
        :title="assistantReady ? '打开边海防智能助手' : '智能助手加载中…'"
        @click="emit('open-assistant')">
        智能助手
      </el-button>

      <span class="bcd-duty" title="当前值班员（演示）">
        <el-icon><User /></el-icon>
        值班员 · admin
      </span>
    </div>
  </header>
</template>

<script lang="ts">
export default { name: 'AppHeader' }
</script>

<style scoped>
.bcd-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  height: 64px;
  padding: 0 20px;
  background: linear-gradient(180deg, var(--bcd-bg-2), var(--bcd-bg-1));
  border-bottom: 1px solid var(--bcd-border);
  box-shadow: inset 0 -1px 0 rgba(55, 213, 255, 0.25); /* 底部荧青渐变线 */
  position: relative;
  z-index: 100; /* 页面元素 z-index 上限（SDK 阶梯从 99998 起） */
}

.bcd-header-brand {
  display: flex;
  align-items: center;
  gap: 10px;
  color: var(--bcd-cyan);
}

.bcd-header-title {
  margin: 0;
  font-size: 20px;
  font-weight: 700;
  letter-spacing: 4px;
  color: var(--bcd-text);
}

.bcd-header-sub {
  font-size: 10px;
  letter-spacing: 2px;
  color: var(--bcd-text-muted);
  align-self: flex-end;
  padding-bottom: 4px;
}

.bcd-header-right {
  display: flex;
  align-items: center;
  gap: 16px;
}

.bcd-clock {
  font-family: Consolas, 'Courier New', monospace;
  font-size: 14px;
  color: var(--bcd-cyan);
  letter-spacing: 1px;
}

.bcd-svc {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--bcd-text-muted);
}

.bcd-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  display: inline-block;
}

.bcd-svc.ok .bcd-dot {
  background: var(--bcd-ok);
  box-shadow: 0 0 6px var(--bcd-ok);
  animation: bcd-blink 2.4s ease-in-out infinite;
}

.bcd-svc.down .bcd-dot {
  background: var(--bcd-danger);
  box-shadow: 0 0 6px var(--bcd-danger);
}

@keyframes bcd-blink {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.45; }
}

.bcd-duty {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 13px;
  color: var(--bcd-text-muted);
  padding-left: 16px;
  border-left: 1px solid var(--bcd-border);
}
</style>
