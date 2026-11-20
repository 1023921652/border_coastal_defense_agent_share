<script lang="ts" setup>
import type { SimulationApi } from '#/api';

import { computed, ref, watch } from 'vue';

import {
  ElButton,
  ElCollapse,
  ElCollapseItem,
  ElDialog,
  ElInputNumber,
  ElSelect,
  ElOption,
  ElTag,
} from 'element-plus';

import { useKnowledge } from '../composables/useKnowledge';

/**
 * 处置方案模态框：最新 coa_result 帧三态展示 + 指挥员结构化编辑。
 *
 * - 帧为 operator generate_defense_plan 六键原文（summary/targetPlans/
 *   timeline/resourceUsage/planText + headline）：目标指令卡列表 + 全局
 *   概览 + 时间线 + 资源消耗 + 方案原文（战术库 T01~T12 与 LLM 润色链
 *   已随 V1.0 契约退役）
 * - 编辑面：softKill 单条（null=无）+ interceptLayers 梯次行（单目标
 *   最多 3 层对齐 operator 层数预算）；初值 = 帧深拷贝，与初值不等处
 *   黄色高亮 diff 标识
 * - error 帧红字降级；generating 显示中间态提示
 * - 「任务生成」emit submit（PUT 五键整包回写 coa_override_json 同行
 *   覆盖）；「下发任务」emit dispatch（父组件：dirty 先 PUT 定稿 → 本地
 *   取号 taskId → POST /agent/task → 回显 taskId）
 */
defineOptions({ name: 'CoaDialog' });

const props = defineProps<{
  coa: null | SimulationApi.CoaResult;
  generating: boolean;
  /** 下发任务成功后的短暂展示态（按钮置「已下发」，父组件定时复位） */
  dispatched?: boolean;
  /** 下发任务提交中（按钮 loading 双锁） */
  dispatching?: boolean;
  /** 任务生成提交中（按钮 loading 双锁） */
  submitting?: boolean;
}>();

const emit = defineEmits<{
  dispatch: [plan: SimulationApi.CoaPlanPayload, dirty: boolean];
  submit: [SimulationApi.CoaPlanPayload];
}>();

const open = defineModel<boolean>('open', { default: false });

// ============ 知识库（装备/能力下拉选项来源；module-level 缓存复用） ============
const { knowledge } = useKnowledge();

const unitOptions = computed(() => knowledge.value?.units ?? []);
const capabilityNames = computed(() =>
  Object.keys(knowledge.value?.capabilities ?? {}),
);

/** 指定装备的能力选项（units[].capabilities 按名引用；知识库缺载返回全量） */
function capsForUnit(unitName: string): string[] {
  if (!unitName) return capabilityNames.value;
  const matched = unitOptions.value.find(
    (u) => u.name === unitName,
  )?.capabilities;
  return matched && matched.length > 0 ? matched : capabilityNames.value;
}

/** 层名映射（operator InterceptionItem.layer 0~3 整数；软杀伤恒 0） */
const LAYER_NAMES: Record<number, string> = {
  0: '软杀伤先导',
  1: '第1层·远程',
  2: '第2层·中程',
  3: '第3层·末端',
};

/** 拦截梯次可编辑层级（1~3 硬杀伤层；0 软杀伤先导属警告查证区） */
const LAYER_OPTIONS: Array<{ label: string; value: number }> = [
  { label: '第1层·远程', value: 1 },
  { label: '第2层·中程', value: 2 },
  { label: '第3层·末端', value: 3 },
];

/** 单目标最大拦截层数（对齐 operator 层数预算封顶 3 层硬约束） */
const MAX_LAYERS = 3;

// ============ 编辑态数据（初值 = 帧深拷贝；backend 帧恒 override 优先落定） ============

const editablePlan = ref<null | SimulationApi.CoaPlanPayload>(null);

/** 打开时的初始快照 JSON（dirty 判定基准） */
let initialJson = '';

function resetEditable() {
  const src = props.coa;
  if (!src) {
    editablePlan.value = null;
    initialJson = '';
    return;
  }
  editablePlan.value = JSON.parse(
    JSON.stringify({
      planText: src.planText,
      resourceUsage: src.resourceUsage,
      summary: src.summary,
      targetPlans: src.targetPlans,
      timeline: src.timeline,
    }),
  ) as SimulationApi.CoaPlanPayload;
  initialJson = JSON.stringify(editablePlan.value);
}

// 弹框打开边沿必重建初值（关闭期间真相源可能已被新帧刷新）；打开期间
// 帧实质回流但当前无编辑基础（如 generating→完成）也重建。编辑中
// （editablePlan 非 null）不受轮询引用抖动影响——防编辑被冲掉
watch(
  [open, () => props.coa],
  ([isOpen], [wasOpen]) => {
    if (isOpen && !wasOpen) {
      resetEditable();
      return;
    }
    if (isOpen && !editablePlan.value) resetEditable();
  },
  { immediate: true },
);

/** 是否有未保存修改（下发任务时决定是否先 PUT override 定稿） */
const dirty = computed(
  () =>
    Boolean(editablePlan.value) &&
    initialJson !== '' &&
    JSON.stringify(editablePlan.value) !== initialJson,
);

// ============ diff 标识（与初值帧对比，按 uuid 匹配目标） ============

const initialTargets = computed(
  () => props.coa?.targetPlans ?? [],
);

function origPlan(uuid: string): SimulationApi.TargetPlanItem | undefined {
  return initialTargets.value.find((p) => p.uuid === uuid);
}

function curPlan(uuid: string): SimulationApi.TargetPlanItem | undefined {
  return editablePlan.value?.targetPlans?.find((p) => p.uuid === uuid);
}

/** 拦截层行字段是否被修改（行数变化→新行整体标 modified；按索引比较） */
function layerModified(uuid: string, idx: number, key: string): boolean {
  const origLayers = origPlan(uuid)?.interceptLayers ?? [];
  const cur = curPlan(uuid)?.interceptLayers?.[idx];
  if (!cur) return false;
  const orig = origLayers[idx];
  if (!orig) return true; // 新行整体标 modified
  return orig[key as keyof typeof orig] !== cur[key as keyof typeof cur];
}

/** 软杀伤条目字段是否被修改（null↔条目切换整体标 modified） */
function softKillModified(uuid: string, key: string): boolean {
  const orig = origPlan(uuid)?.softKill ?? null;
  const cur = curPlan(uuid)?.softKill ?? null;
  if (!cur) return false;
  if (!orig) return true;
  return orig[key as keyof typeof orig] !== cur[key as keyof typeof cur];
}

/** 目标整体是否有任何修改（头部角标「已修改」） */
function targetModified(uuid: string): boolean {
  const orig = origPlan(uuid);
  const cur = curPlan(uuid);
  if (!orig || !cur) return Boolean(cur);
  if (Boolean(orig.softKill) !== Boolean(cur.softKill)) return true;
  if (orig.softKill && cur.softKill) {
    for (const key of ['unitName', 'capability', 'launch']) {
      if (softKillModified(uuid, key)) return true;
    }
  }
  const origLen = (orig.interceptLayers ?? []).length;
  const curLen = (cur.interceptLayers ?? []).length;
  if (origLen !== curLen) return true;
  for (let i = 0; i < curLen; i++) {
    for (const key of ['layer', 'unitName', 'capability', 'launch', 'intercept']) {
      if (layerModified(uuid, i, key)) return true;
    }
  }
  return false;
}

// ============ 编辑操作 ============

function addLayer(uuid: string) {
  const tp = curPlan(uuid);
  if (!tp || (tp.interceptLayers ?? []).length >= MAX_LAYERS) return;
  tp.interceptLayers = tp.interceptLayers ?? [];
  tp.interceptLayers.push({
    capability: '',
    distance: 0,
    intercept: 0,
    layer: 1,
    layerName: LAYER_NAMES[1],
    launch: 0,
    pkEffective: 0,
    unitName: '',
  });
}

function removeLayer(uuid: string, idx: number) {
  const tp = curPlan(uuid);
  if (!tp) return;
  tp.interceptLayers?.splice(idx, 1);
}

/** 添加软杀伤条目（单条模型：无→有） */
function addSoftKill(uuid: string) {
  const tp = curPlan(uuid);
  if (!tp || tp.softKill) return;
  tp.softKill = {
    capability: '',
    distance: 0,
    intercept: 0,
    layer: 0,
    layerName: LAYER_NAMES[0],
    launch: 0,
    pkEffective: 0,
    unitName: '',
  };
}

/** 移除软杀伤条目（有→无） */
function removeSoftKill(uuid: string) {
  const tp = curPlan(uuid);
  if (!tp) return;
  tp.softKill = null;
}

/** 提交前同步派生字段：layer→layerName、unitName→unitUid（审计口径完整） */
function deriveFields() {
  for (const tp of editablePlan.value?.targetPlans ?? []) {
    const items = [...(tp.interceptLayers ?? [])];
    if (tp.softKill) items.push(tp.softKill);
    for (const item of items) {
      item.layerName = LAYER_NAMES[item.layer ?? 0] ?? item.layerName ?? '';
      item.unitUid =
        unitOptions.value.find((u) => u.name === item.unitName)?.uid ??
        item.unitUid ??
        '';
    }
  }
}

function onSubmit() {
  if (!editablePlan.value) return;
  deriveFields();
  emit('submit', editablePlan.value);
}

/** 下发任务（父组件：dirty 先 PUT 定稿 → 取号 taskId → POST /agent/task） */
function onDispatch() {
  if (!editablePlan.value) return;
  if (dirty.value) deriveFields();
  emit('dispatch', editablePlan.value, dirty.value);
}

// ============ 展示态 ============

const showStructured = computed(
  () =>
    !props.generating &&
    !props.coa?.error &&
    (props.coa?.targetPlans?.length ?? 0) > 0,
);

function fmtSec(v: null | number | undefined): string {
  return typeof v === 'number' && !Number.isNaN(v) ? `${Math.round(v)}s` : '-';
}

/** 距离 m → km 展示（契约 distance 单位 m） */
function fmtKm(m: null | number | undefined): string {
  return typeof m === 'number' && !Number.isNaN(m)
    ? `${(m / 1000).toFixed(1)} km`
    : '-';
}

function fmtPk(v: null | number | undefined): string {
  return typeof v === 'number' && !Number.isNaN(v)
    ? `${(v * 100).toFixed(0)}%`
    : '-';
}

/** 概览行（summary 摘要键 → 中文标签） */
const SUMMARY_ROWS: Array<{ key: string; label: string }> = [
  { key: 'globalLevelLabel', label: '全局等级' },
  { key: 'nTargets', label: '目标总数' },
  { key: 'nIntercepted', label: '拦截处置' },
  { key: 'nMonitored', label: '仅监视' },
  { key: 'nConstrained', label: '受限处置' },
  { key: 'nSkipped', label: '跳过' },
  { key: 'graphNodes', label: '图节点' },
  { key: 'graphEdges', label: '图边' },
];

const summaryRows = computed(() =>
  SUMMARY_ROWS.map((r) => ({
    ...r,
    value: (editablePlan.value?.summary as Record<string, any> | undefined)?.[
      r.key
    ],
  })).filter((r) => r.value !== undefined && r.value !== null),
);
</script>

<template>
  <ElDialog
    v-model="open"
    title="处置方案"
    width="860px"
    top="6vh"
    append-to-body
    :close-on-click-modal="false"
  >
    <div class="coa-body">
      <div v-if="generating" class="state generating">
        方案生成中（规则算子编排梯次与资源，约需数秒）…
      </div>

      <template v-else-if="coa">
        <div v-if="coa.error" class="state error">{{ coa.error }}</div>
        <template v-else>
          <div class="card-brief">
            <span class="mono brief-sid">态势 {{ coa.situationId }}</span>
            <span class="brief-headline">{{ coa.headline }}</span>
            <span class="brief-targets mono">
              {{ (coa.targetPlans || []).map((t) => t.uuid).join(' / ') }}
            </span>
          </div>

          <!-- 目标指令卡列表（operator 六键原文；战术库/LLM 润色已退役） -->
          <template v-if="showStructured && editablePlan">
            <div v-if="summaryRows.length" class="summary-block">
              <span
                v-for="r in summaryRows"
                :key="r.key"
                class="summary-item"
              >
                {{ r.label }}
                <b class="mono">{{ r.value }}</b>
              </span>
            </div>

            <div class="edit-hint">
              直接修改各目标处置参数（下拉选择）；黄色高亮 = 与原方案不同；
              每目标最多 {{ MAX_LAYERS }} 层拦截（对齐算子硬约束）
            </div>

            <ElCollapse class="targets">
              <ElCollapseItem
                v-for="tp in editablePlan.targetPlans"
                :key="tp.uuid"
                :name="tp.uuid"
              >
                <template #title>
                  <span class="tgt-title">
                    <span class="mono tid">{{ tp.uuid }}</span>
                    <ElTag size="small" type="warning">
                      {{ tp.intentLabel || '-' }}
                    </ElTag>
                    <ElTag size="small" type="danger">
                      {{ tp.threatLevelLabel || '-' }}
                      {{ tp.threatIndex?.toFixed(2) }}
                    </ElTag>
                    <ElTag v-if="tp.monitorOnly" size="small" type="info">
                      仅监视
                    </ElTag>
                    <ElTag v-if="tp.assigned" size="small" type="success">
                      累计概率 {{ fmtPk(tp.cumulativePk) }}
                    </ElTag>
                    <ElTag
                      v-if="targetModified(tp.uuid)"
                      size="small"
                      type="danger"
                      class="mod-tag"
                    >
                      已修改
                    </ElTag>
                  </span>
                </template>

                <div v-if="tp.policyNote" class="policy-note">
                  策略：{{ tp.policyNote }}
                </div>
                <div v-if="tp.skipReason" class="skip-reason">
                  {{ tp.skipReason }}
                </div>
                <div v-if="typeof tp.tcpa === 'number'" class="policy-note mono">
                  TCPA {{ fmtSec(tp.tcpa) }}{{ (tp.tcpa ?? 0) <= 0 ? '（远离）' : '' }}
                </div>

                <!-- monitor_only 目标：算法建议仅监视，指挥员仍可人工调整 -->
                <div v-if="tp.monitorOnly" class="ro-hint">
                  算法建议仅监视跟踪；指挥员可人工调整处置资源
                </div>

                <!-- 行动序列（只读展示；tOffsetS 偏移秒） -->
                <template v-if="tp.actions?.length">
                  <div class="sec-title">行动序列</div>
                  <div
                    v-for="(a, ai) in tp.actions"
                    :key="ai"
                    class="action-line mono"
                  >
                    T+{{ fmtSec(a.tOffsetS) }}｜{{ a.actor || '-' }}｜{{
                      a.action || '-'
                    }}
                  </div>
                </template>

                <!-- 警告查证行动（单条模型：softKill null=无） -->
                <div class="sec-title">
                  警告查证行动
                  <ElButton
                    v-if="!tp.softKill"
                    size="small"
                    plain
                    class="add-btn"
                    @click="addSoftKill(tp.uuid)"
                  >
                    添加行动
                  </ElButton>
                </div>
                <div v-if="tp.softKill" class="row soft-row">
                  <label
                    class="fld"
                    :class="{ modified: softKillModified(tp.uuid, 'unitName') }"
                  >
                    <span class="fld-label">装备</span>
                    <ElSelect
                      v-model="tp.softKill.unitName"
                      size="small"
                      filterable
                      allow-create
                      placeholder="选择/输入装备"
                      class="sel"
                    >
                      <ElOption
                        v-for="u in unitOptions"
                        :key="u.uid"
                        :label="u.name || u.uid"
                        :value="u.name || u.uid"
                      />
                    </ElSelect>
                  </label>
                  <label
                    class="fld"
                    :class="{ modified: softKillModified(tp.uuid, 'capability') }"
                  >
                    <span class="fld-label">能力</span>
                    <ElSelect
                      v-model="tp.softKill.capability"
                      size="small"
                      filterable
                      allow-create
                      placeholder="选择/输入能力"
                      class="sel"
                    >
                      <ElOption
                        v-for="c in capsForUnit(tp.softKill.unitName ?? '')"
                        :key="c"
                        :label="c"
                        :value="c"
                      />
                    </ElSelect>
                  </label>
                  <label
                    class="fld"
                    :class="{ modified: softKillModified(tp.uuid, 'launch') }"
                  >
                    <span class="fld-label">实施(s)</span>
                    <ElInputNumber
                      v-model="tp.softKill.launch"
                      size="small"
                      :min="0"
                      :step="10"
                      controls-position="right"
                      class="num"
                    />
                  </label>
                  <ElButton
                    size="small"
                    type="danger"
                    plain
                    circle
                    class="del-btn"
                    title="删除该警告查证条目"
                    @click="removeSoftKill(tp.uuid)"
                  >
                    −
                  </ElButton>
                </div>
                <div v-if="!tp.softKill" class="empty-layers">
                  无警告查证条目（可「添加行动」分配装备）
                </div>

                <!-- 拦截处置梯次（每行一装备；最多 MAX_LAYERS 层） -->
                <div class="sec-title">
                  拦截处置梯次
                  <ElButton
                    size="small"
                    plain
                    class="add-btn"
                    :disabled="(tp.interceptLayers?.length ?? 0) >= MAX_LAYERS"
                    @click="addLayer(tp.uuid)"
                  >
                    添加梯次
                  </ElButton>
                </div>
                <template
                  v-for="(layer, li) in tp.interceptLayers"
                  :key="li"
                >
                  <div class="row layer-row">
                    <label
                      class="fld"
                      :class="{ modified: layerModified(tp.uuid, li, 'layer') }"
                    >
                      <span class="fld-label">处置类型</span>
                      <ElSelect v-model="layer.layer" size="small" class="sel">
                        <ElOption
                          v-for="opt in LAYER_OPTIONS"
                          :key="opt.value"
                          :label="opt.label"
                          :value="opt.value"
                        />
                      </ElSelect>
                    </label>
                    <label
                      class="fld"
                      :class="{ modified: layerModified(tp.uuid, li, 'unitName') }"
                    >
                      <span class="fld-label">装备</span>
                      <ElSelect
                        v-model="layer.unitName"
                        size="small"
                        filterable
                        allow-create
                        placeholder="选择/输入装备"
                        class="sel"
                      >
                        <ElOption
                          v-for="u in unitOptions"
                          :key="u.uid"
                          :label="u.name || u.uid"
                          :value="u.name || u.uid"
                        />
                      </ElSelect>
                    </label>
                    <label
                      class="fld"
                      :class="{ modified: layerModified(tp.uuid, li, 'capability') }"
                    >
                      <span class="fld-label">能力</span>
                      <ElSelect
                        v-model="layer.capability"
                        size="small"
                        filterable
                        allow-create
                        placeholder="选择/输入能力"
                        class="sel"
                      >
                        <ElOption
                          v-for="c in capsForUnit(layer.unitName ?? '')"
                          :key="c"
                          :label="c"
                          :value="c"
                        />
                      </ElSelect>
                    </label>
                    <label
                      class="fld"
                      :class="{ modified: layerModified(tp.uuid, li, 'launch') }"
                    >
                      <span class="fld-label">发射(s)</span>
                      <ElInputNumber
                        v-model="layer.launch"
                        size="small"
                        :min="0"
                        :step="10"
                        controls-position="right"
                        class="num"
                      />
                    </label>
                    <label
                      class="fld"
                      :class="{ modified: layerModified(tp.uuid, li, 'intercept') }"
                    >
                      <span class="fld-label">交会(s)</span>
                      <ElInputNumber
                        v-model="layer.intercept"
                        size="small"
                        :min="0"
                        :step="10"
                        controls-position="right"
                        class="num"
                      />
                    </label>
                    <ElButton
                      size="small"
                      type="danger"
                      plain
                      circle
                      class="del-btn"
                      title="删除该处置梯次"
                      @click="removeLayer(tp.uuid, li)"
                    >
                      −
                    </ElButton>
                  </div>
                  <div class="layer-meta">
                    距离 {{ fmtKm(layer.distance) }} · 有效杀伤
                    {{ fmtPk(layer.pkEffective) }} · T+{{ fmtSec(layer.launch) }}
                    发射 / T+{{ fmtSec(layer.intercept) }} 交会
                    <template v-if="layer.feasible === false">
                      · ⚠ 不可行：{{ layer.reason || '未说明' }}
                    </template>
                  </div>
                </template>
                <div v-if="!(tp.interceptLayers?.length)" class="empty-layers">
                  无拦截处置梯次（可「添加梯次」分配装备）
                </div>
              </ElCollapseItem>
            </ElCollapse>

            <!-- 全局时间线（timeline 行） -->
            <template v-if="(editablePlan.timeline ?? []).length">
              <div class="sec-title sec-title__block">全局时间线</div>
              <div
                v-for="(row, ri) in editablePlan.timeline"
                :key="ri"
                class="action-line mono"
              >
                T+{{ fmtSec(row.tOffsetS) }}｜{{ row.uuid || '-' }}｜{{
                  row.actor || '-'
                }}｜{{ row.action || '-' }}
              </div>
            </template>

            <!-- 资源消耗（resourceUsage 行） -->
            <template v-if="(editablePlan.resourceUsage ?? []).length">
              <div class="sec-title sec-title__block">资源消耗</div>
              <div
                v-for="(ru, ri) in editablePlan.resourceUsage"
                :key="ru.uid ?? ri"
                class="action-line mono"
              >
                {{ ru.name || ru.uid }}（{{ ru.kind }}·{{ ru.asset }}）：已用
                {{ ru.used ?? 0 }} /
                {{ ru.magazine === -1 ? '不限' : ru.magazine ?? '-' }}
              </div>
            </template>

            <!-- 方案原文（planText 纯文本） -->
            <template v-if="editablePlan.planText">
              <div class="sec-title sec-title__block">方案原文</div>
              <pre class="plan-text">{{ editablePlan.planText }}</pre>
            </template>
          </template>

          <!-- targetPlans 缺失且非 error 帧（异常防御，正常链路不可达） -->
          <div v-else class="state empty">暂无结构化处置指令</div>
        </template>
      </template>

      <div v-else class="state empty">暂无处置方案</div>
    </div>

    <template v-if="!generating && coa && !coa.error && showStructured" #footer>
      <ElButton size="small" @click="open = false">关 闭</ElButton>
      <ElButton
        size="small"
        type="primary"
        :loading="submitting"
        :disabled="submitting || dispatching"
        @click="onSubmit"
      >
        任务生成
      </ElButton>
      <ElButton
        size="small"
        type="success"
        :loading="dispatching"
        :disabled="submitting || dispatched"
        @click="onDispatch"
      >
        {{ dispatched ? '已下发' : '下发任务' }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped>
.coa-body {
  max-height: 68vh;
  overflow-y: auto;
}

.state {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  letter-spacing: 1px;
}

.state.generating {
  color: var(--el-color-primary);
}

.state.error {
  color: var(--el-color-danger);
  line-height: 1.7;
}

.card-brief {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  padding-bottom: 8px;
  margin-bottom: 8px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
  border-bottom: 1px dashed var(--el-border-color);
}

.brief-headline {
  color: var(--el-text-color-primary);
}

.brief-sid {
  color: var(--el-color-primary);
  font-weight: 700;
}

.brief-targets {
  color: var(--el-color-primary);
}

/* summary 概览块（八键摘要行） */
.summary-block {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  padding: 6px 10px;
  margin-bottom: 8px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
  background: var(--el-fill-color-light);
  border-radius: 4px;
}

.summary-item b {
  margin-left: 4px;
  color: var(--el-color-primary);
}

.edit-hint {
  padding: 6px 10px;
  margin-bottom: 8px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
  background: var(--el-fill-color-light);
  border-radius: 4px;
}

.targets :deep(.el-collapse-item__header) {
  height: auto;
  padding: 6px 0;
  line-height: 1.6;
}

.tgt-title {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}

.tid {
  font-weight: 700;
  color: var(--el-color-primary);
}

.mod-tag {
  margin-left: 2px;
}

.policy-note,
.skip-reason {
  margin-bottom: 6px;
  font-size: 12px;
  line-height: 1.7;
  color: var(--el-text-color-secondary);
}

.skip-reason {
  color: var(--el-color-warning);
}

.ro-hint {
  padding: 6px 10px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
  background: var(--el-fill-color-light);
  border-radius: 4px;
}

.action-line {
  margin-bottom: 4px;
  font-size: 12px;
  color: var(--el-text-color-primary);
}

.sec-title {
  display: flex;
  gap: 8px;
  align-items: center;
  margin: 10px 0 6px;
  font-size: 12px;
  font-weight: 700;
  color: var(--el-text-color-primary);
  letter-spacing: 1px;
}

/* 区块级标题（全局时间线/资源消耗/方案原文） */
.sec-title__block {
  padding-top: 6px;
  border-top: 1px dashed var(--el-border-color);
}

.add-btn {
  height: 22px;
  padding: 0 8px;
  font-size: 11px;
}

/* 添加按钮统一推到区块标题行最右 */
.sec-title .add-btn {
  margin-left: auto;
}

.row {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  padding: 6px 8px;
  margin-bottom: 6px;
  background: var(--el-fill-color-lighter);
  border-radius: 4px;
}

.layer-row {
  background: color-mix(in srgb, var(--el-color-primary) 3%, transparent);
}

/* 拦截层只读 meta 行（算子时序/概率数据，不可编辑） */
.layer-meta {
  margin: -2px 8px 6px;
  font-family: 'Consolas', monospace;
  font-size: 11px;
  color: var(--el-text-color-secondary);
}

.fld {
  display: flex;
  gap: 4px;
  align-items: center;
}

.fld-label {
  font-size: 11px;
  color: var(--el-text-color-secondary);
  white-space: nowrap;
}

/* diff 高亮：被修改字段左侧黄色竖条 + 微黄背景 */
.fld.modified {
  padding: 2px 6px;
  background: color-mix(in srgb, var(--el-color-warning) 12%, transparent);
  border-left: 3px solid var(--el-color-warning);
  border-radius: 3px;
}

.sel {
  width: 150px;
}

.num {
  width: 110px;
}

.del-btn {
  margin-left: auto;
}

.empty-layers {
  padding: 6px 10px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

/* 方案原文（planText 纯文本预览，保留换行） */
.plan-text {
  max-height: 220px;
  padding: 8px 10px;
  margin: 0;
  overflow-y: auto;
  font-family: 'Consolas', monospace;
  font-size: 11.5px;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-all;
  background: var(--el-fill-color-lighter);
  border-radius: 4px;
}

.mono {
  font-family: 'Consolas', monospace;
}
</style>
