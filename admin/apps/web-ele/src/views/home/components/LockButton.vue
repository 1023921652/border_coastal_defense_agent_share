<script lang="ts" setup>
import { computed } from 'vue';

/**
 * V3 窗口标题栏锁定按钮（「1+N」混排的锁交互统一入口）：未锁显开锁图标
 * （点击=钉住当前全局焦点目标）；锁定态闭锁图标青色高亮 + 旁显锁定目标
 * uuid 徽标（点击=解除锁定回随全局焦点）。内联 SVG 零依赖；色值取
 * .insight-root 上的 V3 CSS 变量（按 DOM 继承生效）。
 */
defineOptions({ name: 'LockButton' });

const props = withDefaults(
  defineProps<{
    /** 是否已锁定（锁定态=闭锁图标高亮 + uuid 徽标） */
    locked?: boolean;
    /** 锁定目标 uuid（锁定态徽标文案；未锁时为 null） */
    lockTid?: null | string;
    /** 禁用（无目标可锁时由父层置灰） */
    disabled?: boolean;
  }>(),
  { disabled: false, lockTid: null },
);

const emit = defineEmits<{ toggle: [] }>();

const title = computed(() =>
  props.locked
    ? `解除锁定${props.lockTid ? `（当前 ${props.lockTid}）` : ''} · 回随全局焦点`
    : '锁定当前焦点目标（全局焦点再切不影响本窗口）',
);
</script>

<template>
  <button
    class="lbtn"
    :class="{ 'is-locked': locked }"
    :disabled="disabled"
    :title="title"
    type="button"
    @click.stop="emit('toggle')"
  >
    <!-- 闭锁（locked）/ 开锁（unlocked）两态：stroke 图标随 currentColor 变色 -->
    <svg
      class="lbtn__icon"
      fill="none"
      stroke="currentColor"
      stroke-linecap="round"
      stroke-width="2"
      viewBox="0 0 24 24"
    >
      <template v-if="locked">
        <rect height="9" rx="2" width="14" x="5" y="11"></rect>
        <path d="M8.5 11V7a3.5 3.5 0 0 1 7 0v4"></path>
      </template>
      <template v-else>
        <rect height="9" rx="2" width="14" x="5" y="11"></rect>
        <path d="M8.5 11V7a3.5 3.5 0 0 1 6.9-.9"></path>
      </template>
    </svg>
    <span v-if="locked && lockTid" class="lbtn__tid num">{{ lockTid }}</span>
  </button>
</template>

<style scoped>
.lbtn {
  display: inline-flex;
  flex-shrink: 0;
  gap: 4px;
  align-items: center;
  padding: 2px 4px;
  color: var(--txt-faint);
  cursor: pointer;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 2px;
  transition:
    color 0.15s ease,
    border-color 0.15s ease;
}

.lbtn:hover {
  color: var(--txt-dim);
  border-color: rgba(0, 229, 255, 0.25);
}

.lbtn__icon {
  width: 13px;
  height: 13px;
}

/* 锁定态：青色高亮常亮（与大屏焦点高亮同色系） */
.lbtn.is-locked {
  color: var(--cyan);
  border-color: rgba(0, 229, 255, 0.45);
  background: rgba(0, 229, 255, 0.08);
  box-shadow: 0 0 8px rgba(0, 229, 255, 0.18);
}

.lbtn__tid {
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.5px;
}

.lbtn:disabled {
  color: var(--txt-faint);
  cursor: not-allowed;
  opacity: 0.45;
}

.lbtn:disabled:hover {
  color: var(--txt-faint);
  border-color: transparent;
}
</style>
