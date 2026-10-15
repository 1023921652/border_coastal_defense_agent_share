<script setup lang="ts">
// 辖区态势图：CSS 网格海面 + conic-gradient 雷达扫描 + 研判目标点位
// （situation store 的 position 经纬度线性映射到画布百分比；无 GIS 依赖）
import { computed } from 'vue'
import { useSituationStore, type ThreatLevel } from '../../store/situation'

const { state } = useSituationStore()

// 剧本坐标系（与 tracks.ts 模拟器同域，原点=指挥所 121.62/31.20）：
// 经度 121.48~121.76（±13km）/ 纬度 31.10~31.30
const LON_MIN = 121.48
const LON_MAX = 121.76
const LAT_MIN = 31.1
const LAT_MAX = 31.3

interface MapTarget {
  id: string
  x: number
  y: number
  tone: 'cyan' | 'ok' | 'warn' | 'danger'
  score: string
}

const TONE_BY_LEVEL: Record<ThreatLevel, MapTarget['tone']> = {
  low: 'cyan', moderate: 'ok', high: 'warn', severe: 'danger',
}

const targets = computed<MapTarget[]>(() =>
  Object.values(state.latestByTarget)
    .filter((t) => t.position)
    .map((t) => {
      const p = t.position!
      const x = 5 + ((p.lon - LON_MIN) / (LON_MAX - LON_MIN)) * 90
      const y = 95 - ((p.lat - LAT_MIN) / (LAT_MAX - LAT_MIN)) * 90
      return {
        id: t.tid,
        x: Math.min(96, Math.max(4, x)),
        y: Math.min(94, Math.max(6, y)),
        tone: t.degraded ? 'ok' : TONE_BY_LEVEL[t.threat_level],
        score: t.threat_index.toFixed(2),
      }
    }),
)
</script>

<template>
  <div class="bcd-map-card">
    <div class="bcd-map-title">
      <span class="bcd-map-title-main">辖区态势图</span>
      <span class="bcd-map-title-sub">AI 研判点位 · {{ targets.length }} 目标</span>
    </div>

    <div class="bcd-map" role="img" aria-label="辖区态势（雷达扫描与研判目标点位）">
      <!-- 经纬网格 -->
      <div class="bcd-grid" aria-hidden="true" />

      <!-- 雷达扫描（prefers-reduced-motion 下停转，见 style 尾部） -->
      <div class="bcd-radar" aria-hidden="true" />

      <!-- 核心禁区示意（与模拟器 geo_violation 剧本对应） -->
      <div class="bcd-zone" aria-hidden="true" />

      <!-- 研判目标点 -->
      <div
        v-for="t in targets"
        :key="t.id"
        class="bcd-target"
        :data-tone="t.tone"
        :style="{ left: `${t.x}%`, top: `${t.y}%` }"
        :title="`${t.id} · 威胁 ${t.score}`"
      >
        <i class="bcd-target-dot" />
        <span class="bcd-target-label">{{ t.id }}</span>
      </div>

      <div v-if="!targets.length" class="bcd-map-empty">等待研判数据…</div>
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

/* 核心禁区示意（虚线红圈，剧本 T-17 冲入区） */
.bcd-zone {
  position: absolute;
  left: 18%;
  top: 22%;
  width: 26%;
  height: 34%;
  border: 1px dashed rgba(255, 92, 92, 0.45);
  border-radius: 10px;
  background: rgba(255, 92, 92, 0.05);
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

.bcd-map-empty {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--bcd-text-muted);
  font-size: 12px;
  letter-spacing: 2px;
}

@media (prefers-reduced-motion: reduce) {
  .bcd-radar,
  .bcd-target[data-tone='danger'] .bcd-target-dot {
    animation: none;
  }
}
</style>
