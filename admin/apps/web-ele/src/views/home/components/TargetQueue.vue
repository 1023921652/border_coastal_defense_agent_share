<script lang="ts" setup>
import type { StageTrio } from '../composables/useInsightFeed';

import { computed } from 'vue';

import { IFF_COLORS, IFF_LABELS, typeLabelOf } from '../constants/insight';

/**
 * V3 左列目标队列（数据渠道严格划分）：行身份 ← 航迹窗口目标
 * （track_registry 实时，含友方——新目标秒级出现不等研判，友方行显
 * 「友方目标不参与研判」专态）；右上角敌我徽章 ← iff（敌方/友方/未知，
 * 与 W2/W3 身份行同源色板）；排序 ← 末次已知威胁指数降序（useInsightFeed
 * 跨轮持久排序键——轮切换不归零防整列跳位，友方/新目标无值垫底）；
 * 行尾研判进度条 ← useInsightFeed.stageStatesByTid 三段状态（与 W1 矩阵
 * 前Ⅲ列单一真相源同源同步；Ⅰ 主控智能体 → Ⅱ 海防研判graph → Ⅲ 态势
 * 分析智能体；连续无分割条：宽度=(终结段+run 半步)/3——暗=未开工/
 * 半步流光=研判中/实色=部分终结/满条辉光=完成，hold 叠橙色系）。轮切
 * 重建（.prog :key=轮 trace_id）——新一轮不播满条倒退收缩过渡，从零
 * 起步增长到当前进度（prog-grow-in 挂载动画 + is-run 流光并行，半步
 * 流光可见性保留）。
 * 意图/威胁明细列已移除（明细由 W2/W3 服务焦点目标），告警红标已移除
 * （告警归综合态势顶栏 ticker）。
 */
defineOptions({ name: 'TargetQueue' });

const props = defineProps<{
  /** 目标身份色（uuid → 色，useInsightFeed 派生同源色） */
  colorMap?: Map<string, string>;
  /** 焦点目标 id（行高亮） */
  focusTid?: null | string;
  /** 逐窗口锁定目标（win → uuid；行上显示锁定标记——恒显全量语义不变） */
  lockedTids?: Record<string, null | string>;
  /** 研判轮锚点（pipeline.trace_id，每轮唯一轮内稳定）——轮切重建进度条，
   *  新一轮不播上一轮满条的倒退收缩过渡（从当前进度重新起步） */
  roundKey?: string;
  /** 逐目标研判三段状态（uuid → {s1,s2,s3}，与 W1 矩阵前Ⅲ列单一真相源） */
  stageStatesByTid?: Map<string, StageTrio>;
  /** 航迹窗口目标（身份基座） */
  targets: InsightApi_WindowTarget[];
  /** 末次已知威胁指数（uuid → 0~1，跨轮持久排序键；友方/新目标无值垫底） */
  lastThreatIndexByTid?: Map<string, number>;
}>();

const emit = defineEmits<{ select: [uuid: string] }>();

type InsightApi_WindowTarget = import('#/api').InsightApi.WindowTarget;

/** 友方无研判语义的兜底三元组（feed Map 缺行退暗条，不误显 skip 文案） */
const IDLE_TRIO: StageTrio = { s1: 'idle', s2: 'idle', s3: 'idle' };

interface Row {
  color: string;
  iff: { color: string; label: string };
  isFocus: boolean;
  lockCount: number;
  /** 进度条元数据（null=友方 skip 文案） */
  prog: null | { cls: string; width: number };
  typeLabel: string;
  uuid: string;
}

const rows = computed<Row[]>(() => {
  const sorted = props.targets.toSorted((a, b) => {
    const ta = props.lastThreatIndexByTid?.get(a.uuid) ?? 0;
    const tb = props.lastThreatIndexByTid?.get(b.uuid) ?? 0;
    return tb - ta;
  });
  return sorted.map((t) => ({
    color: props.colorMap?.get(t.uuid) ?? 'rgba(0, 229, 255, 0.3)',
    // 敌我徽章（右上角）：iff 枚举缺席/非法值兜底「未知」橙
    iff: {
      color: IFF_COLORS[t.iff ?? ''] ?? '#FF9F43',
      label: IFF_LABELS[t.iff ?? ''] ?? '未知',
    },
    isFocus: t.uuid === props.focusTid,
    lockCount: Object.values(props.lockedTids ?? {}).filter(
      (tid) => tid === t.uuid,
    ).length,
    prog:
      t.iff === 'friendly'
        ? null
        : progMeta(props.stageStatesByTid?.get(t.uuid) ?? IDLE_TRIO),
    typeLabel: typeLabelOf(t),
    uuid: t.uuid,
  }));
});

/** 三段状态 → 进度条元数据：宽度=(已终结段数 + run 半步)/3——run 以半步
 *  流光可见（0 宽流光不可见，轮切瞬间与 W1 Ⅰ脉冲同步的关键）；全终结=
 *  完成满条、无 run 有终结=is-partial 实色（空窗轮 Ⅰ done/失败中止残局）；
 *  hold 任一存在叠 is-deg 橙色系 */
function progMeta(p: StageTrio): { cls: string; width: number } {
  const states = [p.s1, p.s2, p.s3];
  const ended = states.filter((s) => s === 'done' || s === 'hold').length;
  const anyRun = states.includes('run');
  let stageCls = '';
  if (ended === 3) stageCls = 'is-complete';
  else if (anyRun) stageCls = 'is-run';
  else if (ended > 0) stageCls = 'is-partial';
  return {
    cls: [stageCls, states.includes('hold') ? 'is-deg' : '']
      .filter(Boolean)
      .join(' '),
    width: ((ended + (anyRun ? 0.5 : 0)) / 3) * 100,
  };
}
</script>

<template>
  <div class="queue">
    <div
      v-for="t in rows"
      :key="t.uuid"
      class="qcard"
      :class="{ focus: t.isFocus }"
      :style="{ borderLeftColor: t.color }"
      @click="emit('select', t.uuid)"
    >
      <div class="r1">
        <span class="cd" :style="{ background: t.color }"></span>
        <span class="tid num">{{ t.uuid }}</span>
        <span class="nm">{{ t.typeLabel }}</span>
        <span
          v-if="t.lockCount > 0"
          class="lk"
          :title="`被 ${t.lockCount} 个窗口锁定`"
        >
          <svg
            fill="none"
            stroke="currentColor"
            stroke-linecap="round"
            stroke-width="2.4"
            viewBox="0 0 24 24"
          >
            <rect height="9" rx="2" width="14" x="5" y="11"></rect>
            <path d="M8.5 11V7a3.5 3.5 0 0 1 7 0v4"></path>
          </svg>
          <i class="num">×{{ t.lockCount }}</i>
        </span>
        <span class="iff num" :style="{ color: t.iff.color }">
          {{ t.iff.label }}
        </span>
      </div>

      <!-- 研判进度（← stageStatesByTid 三段状态，与 W1 矩阵前Ⅲ列同源同步；
           连续无分割条：宽度=(终结段+run 半步)/3——暗=未开工 流光=研判中
           实色=部分终结 满条辉光=已完成，hold 叠橙色系） -->
      <div class="r3">
        <span class="r3__label">研判进度</span>
        <div
          v-if="t.prog"
          :key="roundKey"
          class="prog"
          :class="t.prog.cls"
          title="Ⅰ 主控智能体 → Ⅱ 海防研判graph → Ⅲ 态势分析智能体"
        >
          <i :style="{ width: `${t.prog.width}%` }"></i>
        </div>
        <span v-else class="r3__skip">友方目标不参与研判</span>
      </div>
    </div>
    <p v-if="rows.length === 0" class="empty">暂无态势目标</p>
  </div>
</template>

<style scoped>
.queue {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.qcard {
  position: relative;
  padding: 8px 10px;
  cursor: pointer;
  background: var(--bg3);
  border: 1px solid rgba(122, 147, 176, 0.22);
  border-left-width: 3px;
  transition:
    background 0.15s ease,
    transform 0.15s ease;
  animation: insight-slidein 0.35s ease;
}

.qcard:hover {
  background: var(--bg4);
  transform: translateX(2px);
}

.qcard.focus {
  background: linear-gradient(120deg, rgba(0, 229, 255, 0.12), var(--bg3));
  border-color: rgba(0, 229, 255, 0.55);
  border-left-color: var(--cyan) !important;
  box-shadow: 0 0 14px rgba(0, 229, 255, 0.22);
}

.r1 {
  display: flex;
  gap: 6px;
  align-items: baseline;
  min-width: 0;
}

.cd {
  flex-shrink: 0;
  width: 9px;
  height: 9px;
  border-radius: 50%;
  align-self: center;
}

.tid {
  flex-shrink: 0;
  font-size: 12.5px;
  font-weight: 700;
  color: var(--txt);
}

.nm {
  flex: 1;
  overflow: hidden;
  font-size: 11px;
  color: var(--txt-dim);
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 敌我徽章（右上角）：iff 三值描边徽章（友绿/敌红/未知橙，W2/W3 同源） */
.iff {
  flex-shrink: 0;
  margin-left: auto;
  padding: 0 5px;
  font-size: 12px;
  font-weight: 900;
  border: 1px solid currentcolor;
  border-radius: 2px;
}

/* 锁定标记：该目标被 N 个窗口锁定（1+N 混排状态可见性，青色系同锁按钮） */
.lk {
  display: inline-flex;
  flex-shrink: 0;
  gap: 1px;
  align-items: center;
  color: var(--cyan);
}

.lk svg {
  width: 9px;
  height: 9px;
}

.lk i {
  font-size: 9px;
  font-style: normal;
  font-weight: 700;
}

/* 研判进度行：左标签 + 连续进度条（无分割线，三段折算 1/3 宽度步进）。
   状态全靠条形自表达：暗轨道=待研判、青色流光=研判中、满条青绿辉光=
   已完成；degraded 橙色系变体（span 落库=环节已结束，失败明细由 W1/W7
   呈现，队列只标色） */
.r3 {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-top: 5px;
}

.r3__label {
  flex-shrink: 0;
  font-size: 9.5px;
  letter-spacing: 1px;
  color: var(--txt-faint);
}

.r3__skip {
  flex: 1;
  font-size: 9.5px;
  color: var(--txt-faint);
}

.prog {
  flex: 1;
  height: 4px;
  overflow: hidden;
  border-radius: 2px;
  background: var(--bg4);
}

.prog i {
  display: block;
  height: 100%;
  border-radius: 2px;
  transition: width 0.5s cubic-bezier(0.2, 0.8, 0.3, 1);
  /* 挂载起步动画（轮切重建/新行入窗播一次）：from 0 → 绑定宽（to 缺省=
     当前计算值）；与 transition 正交——轮内推进仍走 transition */
  animation: prog-grow-in 0.5s cubic-bezier(0.2, 0.8, 0.3, 1);
}

@keyframes prog-grow-in {
  from {
    width: 0;
  }
}

/* 研判中：青色流光扫描（keyframes 挂 index.vue 全局区，与 breathe 同范式） */
.prog.is-run i {
  background: linear-gradient(
    90deg,
    rgba(0, 229, 255, 0.25),
    var(--cyan),
    rgba(0, 229, 255, 0.25)
  );
  background-size: 200% 100%;
  animation: insight-prog-flow 1.1s linear infinite;
}

/* 完成：满条实色青绿渐变 + 辉光（替代原「已完成」文字） */
.prog.is-complete i {
  background: linear-gradient(90deg, var(--cyan), var(--green));
  box-shadow: 0 0 6px rgba(0, 229, 255, 0.35);
}

/* 降级变体：橙流光 / 橙实色 */
.prog.is-run.is-deg i {
  background: linear-gradient(
    90deg,
    rgba(255, 159, 67, 0.25),
    var(--orange),
    rgba(255, 159, 67, 0.25)
  );
  background-size: 200% 100%;
}

.prog.is-complete.is-deg i {
  background: linear-gradient(90deg, var(--orange), #ff6b81);
  box-shadow: 0 0 6px rgba(255, 159, 67, 0.35);
}

/* 部分终结实色（无 run 段：空窗轮 Ⅰ done / 失败中止残局）——半程青/橙
   实色补齐「已亮列但无流光」可见性（与 W1 对应列 done/hold 同步） */
.prog.is-partial i {
  background: var(--cyan);
}

.prog.is-partial.is-deg i {
  background: var(--orange);
}

.empty {
  padding: 18px 0;
  font-size: 12px;
  letter-spacing: 3px;
  color: var(--txt-faint);
  text-align: center;
}
</style>
