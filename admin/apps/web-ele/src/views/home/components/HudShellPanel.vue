<script lang="ts" setup>
/**
 * V3 HUD 窗口统一壳：8 段渐变四角窗角 + 标题栏（dot / 标题 / agent 紫标 /
 * 右侧状态槽）+ 可选空态层。
 *
 * 真实数据窗口与占位壳窗口共用——壳窗口传 empty 即盖「业务待接入」
 * 空态层；真实窗口不传 empty 走默认插槽。色值取 .insight-root 上的
 * V3 CSS 变量（index.vue 定义，按 DOM 继承生效）。
 */
defineOptions({ name: 'HudShellPanel' });

withDefaults(
  defineProps<{
    /** 算子/智能体标签（标题栏紫色 tag，如「意图识别算子」） */
    agent?: string;
    /** true=盖空态层（壳窗口 / 数据缺失） */
    empty?: boolean;
    /** 空态文案 */
    emptyText?: string;
    /** 窗口编号水印（W1~W7） */
    id?: string;
    /** 标题 */
    title: string;
  }>(),
  { agent: '', empty: false, emptyText: '业务待接入', id: '' },
);
</script>

<template>
  <section class="panel">
    <header class="p-head">
      <span class="dot"></span>
      <span v-if="id" class="pid">{{ id }}</span>
      <h3 class="name">{{ title }}</h3>
      <span v-if="agent" class="agent">{{ agent }}</span>
      <div class="st">
        <slot name="header-extra"></slot>
      </div>
    </header>

    <div class="p-body">
      <!-- 空态时默认插槽不渲染（内部彻底空白，仅空态层——半透明覆盖层
           透出内容的问题从 DOM 层面消除） -->
      <slot v-if="!empty"></slot>
    </div>

    <div v-if="empty" class="panel__empty">
      <div class="panel__empty-scan"></div>
      <p class="panel__empty-text">{{ emptyText }}</p>
    </div>
  </section>
</template>

<style scoped>
.panel {
  position: relative;
  display: flex;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
  overflow: hidden;
  background: linear-gradient(180deg, var(--bg2), var(--bg1));
  border: 1px solid var(--cyan-dim);
}

/* 四角 L 形窗角：单伪元素 8 段渐变（每角横条 14×2 + 竖条 2×14） */
.panel::before {
  position: absolute;
  inset: -1px;
  pointer-events: none;
  content: '';
  opacity: 0.8;
  background:
    linear-gradient(var(--cyan), var(--cyan)) left 0 top 0 / 14px 2px,
    linear-gradient(var(--cyan), var(--cyan)) left 0 top 0 / 2px 14px,
    linear-gradient(var(--cyan), var(--cyan)) right 0 top 0 / 14px 2px,
    linear-gradient(var(--cyan), var(--cyan)) right 0 top 0 / 2px 14px,
    linear-gradient(var(--cyan), var(--cyan)) left 0 bottom 0 / 14px 2px,
    linear-gradient(var(--cyan), var(--cyan)) left 0 bottom 0 / 2px 14px,
    linear-gradient(var(--cyan), var(--cyan)) right 0 bottom 0 / 14px 2px,
    linear-gradient(var(--cyan), var(--cyan)) right 0 bottom 0 / 2px 14px;
  background-repeat: no-repeat;
}

.p-head {
  display: flex;
  flex-shrink: 0;
  gap: 8px;
  align-items: center;
  padding: 7px 12px 6px;
  background:
    linear-gradient(90deg, rgba(0, 229, 255, 0.07), transparent 65%);
  border-bottom: 1px solid rgba(0, 229, 255, 0.15);
}

.dot {
  flex-shrink: 0;
  width: 7px;
  height: 7px;
  background: var(--cyan);
  border-radius: 50%;
  box-shadow: 0 0 6px var(--cyan);
}

.pid {
  font-family: var(--mono);
  font-size: 10px;
  color: var(--txt-faint);
}

.name {
  overflow: hidden;
  font-size: 13.5px;
  font-weight: 700;
  letter-spacing: 1px;
  color: var(--txt);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.agent {
  flex-shrink: 0;
  padding: 1px 6px;
  font-size: 10.5px;
  color: var(--purple);
  border: 1px solid rgba(165, 91, 234, 0.4);
  border-radius: 2px;
}

.st {
  display: flex;
  flex-shrink: 0;
  gap: 8px;
  align-items: center;
  margin-left: auto;
  font-size: 11px;
  color: var(--txt-dim);
}

.p-body {
  position: relative;
  flex: 1;
  min-height: 0;
  padding: 8px 10px;
  overflow: auto;
}

.p-body::-webkit-scrollbar {
  width: 4px;
  height: 4px;
}

.p-body::-webkit-scrollbar-thumb {
  background: var(--cyan-dim);
}

/* 空态层（盖在 body 上） */
.panel__empty {
  position: absolute;
  inset: 0;
  z-index: 2;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  background: rgba(7, 11, 20, 0.72);
}

.panel__empty-scan {
  width: 40%;
  height: 1px;
  background: linear-gradient(90deg, transparent, rgba(0, 229, 255, 0.55), transparent);
  animation: hud-empty-scan 2.4s ease-in-out infinite;
}

.panel__empty-text {
  font-size: 12px;
  letter-spacing: 4px;
  color: var(--txt-faint);
}

@keyframes hud-empty-scan {
  0% {
    width: 8%;
    opacity: 0.2;
  }

  50% {
    width: 46%;
    opacity: 1;
  }

  100% {
    width: 8%;
    opacity: 0.2;
  }
}
</style>
