<script setup lang="ts">
// 态势图占位：CSS 网格海面 + conic-gradient 雷达扫描 + 静态目标点
// （演示级；生产可替换为 GIS 组件，容器接口不变）
const targets = [
  { x: 28, y: 34, label: 'V-101', tone: 'cyan' },   // 海域目标
  { x: 62, y: 22, label: 'A-204', tone: 'warn' },   // 空域目标（告警）
  { x: 78, y: 58, label: 'V-115', tone: 'cyan' },
  { x: 45, y: 70, label: 'B-077', tone: 'ok' },     // 边域正常
  { x: 55, y: 46, label: 'V-132', tone: 'danger' }, // 高威胁
] as const
</script>

<template>
  <div class="bcd-map-card">
    <div class="bcd-map-title">
      <span class="bcd-map-title-main">辖区态势图</span>
      <span class="bcd-map-title-sub">演示占位 · 实时接入规划中</span>
    </div>

    <div class="bcd-map" role="img" aria-label="辖区态势示意（雷达扫描与目标点位占位）">
      <!-- 经纬网格 -->
      <div class="bcd-grid" aria-hidden="true" />

      <!-- 雷达扫描（prefers-reduced-motion 下停转，见 style 尾部） -->
      <div class="bcd-radar" aria-hidden="true" />

      <!-- 目标点 -->
      <div
        v-for="t in targets"
        :key="t.label"
        class="bcd-target"
        :data-tone="t.tone"
        :style="{ left: `${t.x}%`, top: `${t.y}%` }"
        :title="`${t.label}${t.tone === 'danger' ? '（高威胁）' : t.tone === 'warn' ? '（告警）' : ''}`"
      >
        <i class="bcd-target-dot" />
        <span class="bcd-target-label">{{ t.label }}</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.bcd-map-card {
  background: var(--bcd-bg-1);
  border: 1px solid var(--bcd-border);
  border-radius: 8px;
  padding: 14px 18px;
}

.bcd-map-title {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin-bottom: 10px;
}

.bcd-map-title-main {
  font-size: 14px;
  font-weight: 600;
  letter-spacing: 2px;
  color: var(--bcd-text);
}

.bcd-map-title-sub {
  font-size: 11px;
  color: var(--bcd-text-muted);
}

.bcd-map {
  position: relative;
  height: 360px;
  border-radius: 6px;
  background:
    radial-gradient(ellipse at center, rgba(47, 123, 255, 0.10), transparent 70%),
    var(--bcd-bg-0);
  overflow: hidden;
}

/* 经纬网格线 */
.bcd-grid {
  position: absolute;
  inset: 0;
  background-image:
    linear-gradient(var(--bcd-border) 1px, transparent 1px),
    linear-gradient(90deg, var(--bcd-border) 1px, transparent 1px);
  background-size: 56px 56px;
  opacity: 0.35;
}

/* 雷达扫描扇面 */
.bcd-radar {
  position: absolute;
  left: 50%;
  top: 50%;
  width: 480px;
  height: 480px;
  margin: -240px 0 0 -240px;
  border-radius: 50%;
  background: conic-gradient(
    from 0deg,
    rgba(55, 213, 255, 0.35),
    rgba(55, 213, 255, 0.08) 60deg,
    transparent 120deg
  );
  animation: bcd-sweep 6s linear infinite;
  pointer-events: none;
}

@keyframes bcd-sweep {
  to { transform: rotate(360deg); }
}

.bcd-target {
  position: absolute;
  transform: translate(-50%, -50%);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 3px;
}

.bcd-target-dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: var(--tone-color, var(--bcd-cyan));
  box-shadow: 0 0 8px var(--tone-color, var(--bcd-cyan));
}

.bcd-target[data-tone='cyan'] { --tone-color: var(--bcd-cyan); }
.bcd-target[data-tone='warn'] { --tone-color: var(--bcd-warn); }
.bcd-target[data-tone='ok'] { --tone-color: var(--bcd-ok); }
.bcd-target[data-tone='danger'] { --tone-color: var(--bcd-danger); }

/* 高威胁目标脉冲扩散环 */
.bcd-target[data-tone='danger'] .bcd-target-dot {
  animation: bcd-pulse 1.6s ease-out infinite;
}

@keyframes bcd-pulse {
  0% { box-shadow: 0 0 0 0 rgba(255, 92, 92, 0.6); }
  100% { box-shadow: 0 0 0 14px rgba(255, 92, 92, 0); }
}

.bcd-target-label {
  font-size: 10px;
  font-family: Consolas, monospace;
  color: var(--bcd-text-muted);
  background: rgba(8, 18, 38, 0.8);
  padding: 1px 5px;
  border-radius: 3px;
}

@media (prefers-reduced-motion: reduce) {
  .bcd-radar,
  .bcd-target[data-tone='danger'] .bcd-target-dot {
    animation: none;
  }
}
</style>
