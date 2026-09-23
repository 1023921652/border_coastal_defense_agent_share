<template>
  <div v-if="visible" ref="overlayRef" class="ba-v3-img-modal" role="dialog" aria-modal="true" aria-label="图片预览" @click="$emit('close')">
    <button
      type="button"
      class="ba-v3-img-modal-close"
      aria-label="关闭预览"
      @click.stop="$emit('close')"
    >
      <!-- 关闭图标（lucide x）：文本 × 字形墨迹在 em box 内偏上且随字体漂移，
           SVG 盒子即墨迹边界，flex 居中即精确圆心 -->
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <line x1="18" y1="6" x2="6" y2="18" />
        <line x1="6" y1="6" x2="18" y2="18" />
      </svg>
    </button>
    <img
      :src="currentImage"
      class="ba-v3-img-modal-img"
      alt="图片预览"
      @click.stop
    />
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch, nextTick } from 'vue'
import { registerShortcut, useFocusTrap } from '@/core/keyboard'

const props = defineProps<{
  visible: boolean
  images: string[]
  initialIndex?: number
}>()
const emit = defineEmits<{ close: [] }>()

const currentImage = computed(() => props.images[0] || '')

// ===== 键盘控制：Esc 关闭（modal 级）+ 焦点陷阱 =====
const overlayRef = ref<HTMLElement | null>(null)
let disposeEsc: () => void = () => {}

const trap = useFocusTrap(() => overlayRef.value, {
  initialFocus: () => overlayRef.value?.querySelector<HTMLElement>('.ba-v3-img-modal-close') ?? null,
})

onMounted(() => {
  disposeEsc = registerShortcut({
    id: 'image-modal.close',
    combo: 'escape',
    kind: 'modal',
    allowInInput: true,
    when: () => props.visible,
    handler: () => emit('close'),
  })
})
onBeforeUnmount(() => {
  disposeEsc()
})

watch(
  () => props.visible,
  async (visible) => {
    await nextTick()
    if (visible) {
      trap.activate()
    } else {
      trap.deactivate()
    }
  },
)
</script>

<style scoped lang="scss">
// 严格平移 v3 .ba-v3-img-modal 样式
.ba-v3-img-modal {
  // absolute（非 fixed）：Panel .show 态恒有 transform（scale(1) translateY(0)），
  // 会劫持后代 fixed 元素的 containing block → fixed 只能铺 Panel 盒子且被其
  // overflow:hidden 裁剪；改 absolute 后锚定 .ba-v3-chat-view（position:relative
  // 的直接父级），预览铺满聊天助手区域，Panel 拖拽缩放/最大化自动跟随
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
  // 图片灯箱遮罩复用对话框遮罩 token（跟随主题）
  background: var(--ba-dialog-overlay, rgba(30, 58, 95, 0.85));
  z-index: 9999999;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-direction: column;
  cursor: pointer;
  animation: ba-v3-modal-in 0.2s ease;
}

@keyframes ba-v3-modal-in {
  from {
    opacity: 0;
  }
  to {
    opacity: 1;
  }
}

.ba-v3-img-modal-close {
  position: absolute;
  top: 16px;
  right: 20px;
  width: 44px;
  height: 44px;
  display: flex;
  align-items: center;
  justify-content: center;
  // 恒定深色半透明圆底 + 白字：关闭钮叠在图片内容上（与主题无关），
  // 深色底保证任何 overlay 深浅 / 图片亮暗下都可读（Google Photos 灯箱风格）
  background: rgba(0, 0, 0, 0.35);
  border: none;
  border-radius: 50%;
  color: rgba(255, 255, 255, 0.7);
  cursor: pointer;
  padding: 0;
  transition: color 0.2s, background 0.2s;

  svg {
    width: 20px;
    height: 20px;
    fill: none;
    stroke: currentColor;
    stroke-width: 2;
    stroke-linecap: round;
    stroke-linejoin: round;
  }

  &:focus-visible {
    outline: 2px solid #fff;
    outline-offset: 2px;
  }
}

.ba-v3-img-modal-close:hover {
  background: rgba(0, 0, 0, 0.55);
  color: #fff;
}

.ba-v3-img-modal-img {
  // 百分比（非 vw/vh）：vw/vh 按浏览器视口解析，在 Panel 小盒内必然溢出被裁；
  // % 相对遮罩盒（=聊天区）解析，FilePreview 灯箱同款范式
  max-width: 90%;
  max-height: 85%;
  border-radius: 8px;
  box-shadow: var(--ba-shadow-lg);
  object-fit: contain;
}
</style>
