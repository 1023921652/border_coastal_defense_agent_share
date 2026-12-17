<script lang="ts" setup>
import { computed } from 'vue';

import { TASK_TYPE_STYLES } from '../constants/insight';
import HudShellPanel from './HudShellPanel.vue';
import LockButton from './LockButton.vue';

/**
 * V3 W5 行动方案并行推演（数据源=overview coa 节，coa_by_sid 最近 8 帧
 * 倒序=最新在前）：方案卡列表按帧内主导任务类型着色（tasks 新契约三键帧
 * 无 source，tag=拦截/软杀伤/监视/无），卡头 situationId + headline + 任务
 * 数 + 方案时间（帧 createTime 截短 MM-DD HH:MM；单行放不下时时间先被
 * 压缩至隐藏，headline 恒显省略号）。点击展开逐任务块（taskTypeLabel·
 * 目标·装备·planText pre-line）；error 帧红色态。锁按钮（「1+N」混排：
 * 锁定目标徽标提示——本窗口按帧展示不按目标过滤）。
 */
defineOptions({ name: 'CoaWindow' });

const props = defineProps<{
  /** 方案帧列表（插入序=时间序；组件内倒序最新在前） */
  frames?: SimulationApi_CoaResult[];
  /** 是否已锁定目标（锁按钮高亮态） */
  locked?: boolean;
  /** 锁定目标 uuid（锁定态徽标；未锁 null） */
  lockTid?: null | string;
  /** 航迹窗口无目标——盖「等待数据接入」空态层 */
  waiting?: boolean;
}>();

const emit = defineEmits<{ toggleLock: [] }>();
type SimulationApi_CoaResult = import('#/api').SimulationApi.CoaResult;
type SimulationApi_PlanTask = import('#/api').SimulationApi.PlanTask;

/** 倒序（最新在前）+ 展开态键=situationId（同 sid 重写帧顶替旧帧） */
const framesDesc = computed(
  () => [...(props.frames ?? [])].reverse(),
);

/** 主导任务类型优先级（帧内多任务时取最高强度类型着色） */
const TASK_PRIORITY = ['intercept', 'soft kill', 'monitor', 'none'];

function primaryTypeOf(frame: SimulationApi_CoaResult): string {
  const types = new Set<string>(
    (frame.targetPlans ?? []).map((t) => t.taskType ?? 'none'),
  );
  return TASK_PRIORITY.find((p) => types.has(p)) ?? 'none';
}

function typeStyle(taskType?: string) {
  return (
    TASK_TYPE_STYLES[taskType ?? 'none'] ?? {
      color: '#7C93B0',
      label: taskType || '--',
    }
  );
}

/** 任务块展开文本（taskTypeLabel·目标·装备×数量·planText pre-line） */
function taskBody(t: SimulationApi_PlanTask): string {
  const uuids = (t.targetUuids ?? []).join(',');
  const equips = (t.equipments ?? [])
    .map((e) => `${e.equipmentType || '?'}×${e.quantity ?? '?'}`)
    .join('、');
  const head = `[${t.taskTypeLabel || typeStyle(t.taskType).label}] ${uuids}${
    equips ? `（${equips}）` : ''
  }`;
  return t.planText ? `${head}\n${t.planText}` : head;
}

/** 方案时间截短显示 MM-DD HH:MM（title 悬浮显全格式） */
function fmtTime(createTime?: string) {
  return createTime?.slice(5, 16) ?? '';
}
</script>

<template>
  <HudShellPanel
    id="W5"
    agent="方案生成智能体"
    title="行动方案并行推演"
    :empty="waiting"
    empty-text="等待数据接入"
  >
    <template #header-extra>
      <LockButton
        :disabled="waiting"
        :lock-tid="lockTid"
        :locked="locked"
        @toggle="emit('toggleLock')"
      />
    </template>
    <div class="pane">
      <div v-if="framesDesc.length === 0" class="state-note">
        暂无方案推演记录
      </div>
      <details
        v-for="(f, i) in framesDesc"
        v-else
        :key="`${f.situationId}-${i}`"
        class="coa-card"
        :class="{ 'is-first': i === 0 }"
      >
        <!-- 卡头：主导任务类型 tag + situationId + headline + 任务数 + 方案时间
             （放不下时时间先隐藏——.coa-time 极大 shrink，headline 恒显） -->
        <summary class="coa-head">
          <span
            class="coa-tag"
            :style="{
              color: typeStyle(primaryTypeOf(f)).color,
              borderColor: typeStyle(primaryTypeOf(f)).color,
            }"
          >
            {{ typeStyle(primaryTypeOf(f)).label }}
          </span>
          <span class="coa-sid num">SID {{ f.situationId }}</span>
          <span class="coa-title" :title="f.headline ?? ''">
            {{ f.error ? '方案生成失败' : (f.headline ?? '处置方案') }}
          </span>
          <span v-if="!f.error" class="coa-count num">
            {{ f.targetPlans?.length ?? 0 }} 任务
          </span>
          <span
            v-if="f.createTime"
            class="coa-time num"
            :title="f.createTime"
          >
            {{ fmtTime(f.createTime) }}
          </span>
        </summary>

        <!-- 展开逐任务块（pre-line）；error 帧显示失败原因 -->
        <p v-if="f.error" class="coa-error">{{ f.error }}</p>
        <div v-else class="coa-tasks">
          <p
            v-for="(t, ti) in f.targetPlans ?? []"
            :key="ti"
            class="coa-text-body"
          >
            {{ taskBody(t) }}
          </p>
        </div>
      </details>
    </div>
  </HudShellPanel>
</template>

<style scoped>
.pane {
  height: 100%;
  overflow-y: auto;
}

.state-note {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100%;
  font-size: 12px;
  letter-spacing: 3px;
  color: var(--txt-faint);
}

/* 方案卡：最新一张青色左边条 + 微光 */
.coa-card {
  margin: 0 0 6px;
  font-size: 11px;
  background: var(--bg3);
  border-left: 2px solid var(--txt-faint);
}

.coa-card.is-first {
  border-left-color: var(--cyan);
  background: linear-gradient(90deg, rgba(0, 229, 255, 0.08), var(--bg3));
}

.coa-head {
  display: flex;
  /* nowrap 单行：放不下时走收缩（时间先隐藏）而非换行 */
  flex-wrap: nowrap;
  gap: 6px;
  align-items: baseline;
  padding: 4px 6px;
  cursor: pointer;
  user-select: none;
}

.coa-tag {
  flex-shrink: 0;
  padding: 0 4px;
  font-size: 9.5px;
  font-weight: 700;
  letter-spacing: 1px;
  border: 1px solid;
  border-radius: 2px;
}

.coa-sid {
  flex-shrink: 0;
  color: var(--txt-faint);
}

.coa-title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  font-weight: 600;
  color: var(--txt);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.coa-count {
  flex-shrink: 0;
  color: var(--txt-dim);
}

/* 方案时间（MM-DD HH:MM）：极大 shrink——单行放不下时负空间全由本元素
   承担，先被压缩裁切直至完全隐藏；headline（flex:1 basis 0）恒显 */
.coa-time {
  flex: 0 10000 auto;
  min-width: 0;
  overflow: hidden;
  font-size: 10px;
  color: var(--txt-faint);
  white-space: nowrap;
}

.coa-error {
  padding: 6px 8px;
  font-size: 11px;
  color: var(--red);
  border-top: 1px solid rgba(255, 71, 87, 0.15);
}

.coa-tasks {
  padding: 2px 0 4px;
  background: var(--bg2);
  border-top: 1px solid rgba(0, 229, 255, 0.06);
  border-radius: 0 0 2px 2px;
}

/* 逐任务块（条目展开内容，pre-line 保留换行） */
.coa-text-body {
  margin: 0;
  padding: 4px 8px;
  font-size: 10.5px;
  line-height: 1.6;
  white-space: pre-line;
  color: var(--txt-dim);
  border-bottom: 1px dashed rgba(0, 229, 255, 0.05);
}

.coa-tasks .coa-text-body:last-child {
  border-bottom: none;
}
</style>
