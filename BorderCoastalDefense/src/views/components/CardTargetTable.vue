<script setup lang="ts">
// 研判卡目标数据表格（P0 半屏大卡 full / P1·方案卡关联区 compact 三处复用）
//
// 用原生 table 而非 el-table：军事深蓝风格样式完全自定义（EP 默认浅色主题
// 覆盖复杂），且卡片场景只需只读展示无排序/筛选需求。
// 入参兼容 CardTarget（全字段）与 CoaCardTarget（核心子集）——
// 缺省字段（position/status）对应列显示占位符「—」。
import { computed } from 'vue'
import type { CardTarget, CoaCardTarget, ThreatLevel } from '../../store/situation'

const props = defineProps<{
  targets: ReadonlyArray<CardTarget | CoaCardTarget>
  /** 紧凑模式：12px 小字、只显前 5 列（P1 提示卡/方案卡关联区） */
  compact?: boolean
}>()

const IFF_LABEL: Record<string, string> = {
  friendly: '我方', hostile: '敌方', unknown: '未定性',
}

interface Row {
  tid: string
  name: string
  iffLabel: string
  isHostile: boolean
  intent: string
  threatText: string
  threat_level?: ThreatLevel
  threatLevelLabel: string
  /** 航速/航向（无位置数据为 null） */
  motion: string
  degraded: boolean
}

const KN_PER_MS = 1 / 0.5144

const rows = computed<Row[]>(() =>
  props.targets.map((t) => {
    // CoaCardTarget（方案卡关联摘要）无 position/status，缺省列显示「—」
    const pos = 'position' in t ? t.position : null
    const status = 'status' in t ? t.status : undefined
    return {
      tid: t.tid,
      name: t.name ?? '',
      iffLabel: IFF_LABEL[t.iff] ?? '未定性',
      isHostile: t.iff === 'hostile',
      intent: t.intent_label || '未知',
      threatText: t.threat_index.toFixed(2),
      threat_level: 'threat_level' in t ? t.threat_level : undefined,
      threatLevelLabel: t.threat_level_label ?? '—',
      motion: pos != null
        ? `${(pos.speed * KN_PER_MS).toFixed(1)}节 / ${pos.heading?.toFixed(0) ?? '—'}°`
        : '',
      degraded: status !== undefined && status !== 'ok',
    }
  }),
)

/** 威胁等级着色（指数列与等级列共用；无英文 level 的精简目标按中文档位归一） */
function levelClass(level?: ThreatLevel, label?: string): string {
  if (level === 'severe' || level === 'high' || label === '严重' || label === '重要') return 'is-danger'
  if (level === 'moderate' || label === '一般') return 'is-warn'
  return 'is-muted'
}
</script>

<template>
  <table class="bcd-ctt" :class="{ 'is-compact': props.compact }">
    <thead>
      <tr>
        <th>目标编号</th>
        <th>敌我</th>
        <th class="bcd-ctt-intent">意图</th>
        <th>威胁指数</th>
        <th>威胁等级</th>
        <th v-if="!props.compact">航速/航向</th>
        <th v-if="!props.compact">状态</th>
      </tr>
    </thead>
    <tbody>
      <tr v-if="!rows.length">
        <td class="bcd-ctt-empty" :colspan="props.compact ? 5 : 7">无目标数据</td>
      </tr>
      <tr v-for="r in rows" :key="r.tid">
        <td class="bcd-ctt-id">
          {{ r.tid }}<template v-if="r.name">（{{ r.name }}）</template>
        </td>
        <td :class="{ 'bcd-ctt-black': r.isHostile }">{{ r.iffLabel }}</td>
        <td class="bcd-ctt-intent" :title="r.intent">{{ r.intent }}</td>
        <td :class="levelClass(r.threat_level, r.threatLevelLabel)">{{ r.threatText }}</td>
        <td :class="levelClass(r.threat_level, r.threatLevelLabel)">{{ r.threatLevelLabel }}</td>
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
