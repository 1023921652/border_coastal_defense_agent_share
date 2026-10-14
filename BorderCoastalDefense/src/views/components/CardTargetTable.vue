<script setup lang="ts">
// 研判卡目标数据表格（P0 半屏大卡 full / P1·方案卡关联区 compact 三处复用）
//
// 用原生 table 而非 el-table：军事深蓝风格样式完全自定义（EP 默认浅色主题
// 覆盖复杂），且卡片场景只需只读展示无排序/筛选需求。
// 入参兼容 CardTarget（全字段）与 CoaCardTarget（5 字段精简）——
// 缺省字段（position/anomaly_tags/status）对应列显示占位符「—」。
import { computed } from 'vue'
import type { CardTarget, CoaCardTarget, ThreatLevel } from '../../store/situation'

const props = defineProps<{
  targets: ReadonlyArray<CardTarget | CoaCardTarget>
  /** 紧凑模式：12px 小字、只显前 5 列（P1 提示卡/方案卡关联区） */
  compact?: boolean
}>()

const FLAG_LABEL: Record<string, string> = {
  black: '黑名单', white: '白名单', unknown: '未定性',
}

const LEVEL_LABEL: Record<ThreatLevel, string> = {
  low: '低', medium: '中', high: '高', critical: '危急',
}

interface Row {
  target_id: string
  flagLabel: string
  isBlack: boolean
  intent: string
  threat_score: number
  threat_level: ThreatLevel
  anomalyText: string
  /** 航速/航向（无位置数据为 null） */
  motion: string
  degraded: boolean
}

const rows = computed<Row[]>(() =>
  props.targets.map((t) => {
    // CoaCardTarget（方案卡关联摘要）仅 5 字段，缺省列显示「—」
    const pos = 'position' in t ? t.position : null
    const tags = 'anomaly_tags' in t ? t.anomaly_tags : undefined
    const status = 'status' in t ? t.status : undefined
    return {
      target_id: t.target_id,
      flagLabel: FLAG_LABEL[t.flag] ?? '未定性',
      isBlack: t.flag === 'black',
      intent: t.intent || '未知',
      threat_score: t.threat_score,
      threat_level: t.threat_level,
      anomalyText: tags?.length ? tags.join('·') : '',
      motion: pos != null ? `${pos.sog ?? '—'}节 / ${pos.cog ?? '—'}°` : '',
      degraded: status !== undefined && status !== 'ok',
    }
  }),
)

/** 威胁等级着色（分数列与等级列共用） */
function levelClass(level: ThreatLevel): string {
  if (level === 'critical' || level === 'high') return 'is-danger'
  if (level === 'medium') return 'is-warn'
  return 'is-muted'
}
</script>

<template>
  <table class="bcd-ctt" :class="{ 'is-compact': props.compact }">
    <thead>
      <tr>
        <th>目标编号</th>
        <th>名单属性</th>
        <th class="bcd-ctt-intent">意图</th>
        <th>威胁分</th>
        <th>威胁等级</th>
        <th v-if="!props.compact">异常标签</th>
        <th v-if="!props.compact">航速/航向</th>
        <th v-if="!props.compact">状态</th>
      </tr>
    </thead>
    <tbody>
      <tr v-if="!rows.length">
        <td class="bcd-ctt-empty" :colspan="props.compact ? 5 : 8">无目标数据</td>
      </tr>
      <tr v-for="r in rows" :key="r.target_id">
        <td class="bcd-ctt-id">{{ r.target_id }}</td>
        <td :class="{ 'bcd-ctt-black': r.isBlack }">{{ r.flagLabel }}</td>
        <td class="bcd-ctt-intent" :title="r.intent">{{ r.intent }}</td>
        <td :class="levelClass(r.threat_level)">{{ r.threat_score }}</td>
        <td :class="levelClass(r.threat_level)">{{ LEVEL_LABEL[r.threat_level] }}</td>
        <td v-if="!props.compact">{{ r.anomalyText || '—' }}</td>
        <td v-if="!props.compact">{{ r.motion || '—' }}</td>
        <td v-if="!props.compact" :class="r.degraded ? 'bcd-ctt-black' : 'is-muted'">
          {{ r.degraded ? '研判降级' : '正常' }}
        </td>
      </tr>
    </tbody>
  </table>
</template>

<style scoped>
.bcd-ctt {
  width: 100%;
  border-collapse: collapse;
  table-layout: fixed;
  font-size: 15px;
  color: var(--bcd-text);
}

.bcd-ctt.is-compact {
  font-size: 12px;
}

.bcd-ctt th {
  font-size: 0.82em;
  font-weight: 600;
  letter-spacing: 1px;
  color: var(--bcd-text-muted);
  text-align: left;
  padding: 4px 8px;
  border-bottom: 1px solid rgba(255, 255, 255, 0.18);
  white-space: nowrap;
}

.bcd-ctt td {
  padding: 6px 8px;
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--bcd-text-muted);
}

.bcd-ctt tbody tr:last-child td {
  border-bottom: none;
}

.bcd-ctt-id {
  font-weight: 700;
  color: var(--bcd-text);
}

.bcd-ctt-black {
  color: var(--bcd-danger);
  font-weight: 600;
}

.bcd-ctt .is-danger {
  color: var(--bcd-danger);
  font-weight: 700;
}

.bcd-ctt .is-warn {
  color: var(--bcd-warn);
  font-weight: 600;
}

.bcd-ctt .is-muted {
  color: var(--bcd-text-muted);
}

/* 意图列弹性收窄：长文本 ellipsis + title 悬浮全文 */
.bcd-ctt-intent {
  width: 26%;
}

.bcd-ctt-empty {
  text-align: center;
  color: var(--bcd-text-muted);
  letter-spacing: 2px;
  padding: 14px 0;
}
</style>
