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
 * 处置方案模态框：最新 coa_result 三态展示 + 指挥员结构化编辑。
 *
 * - structured 存在：目标指令卡列表（targets-only 下发载荷渲染；每目标
 *   战术多选 + soft_kills + intercept_layers 下拉编辑，单目标最多 3 层
 *   拦截对齐 operator 层数预算；初值 = override ?? structured 深拷贝，
 *   与 structured 原值不等处黄色高亮 diff 标识；每目标 ≥1 战术行内校验）
 * - error 帧红字降级；generating 显示中间态提示（md 方案文本已废除，
 *   无 md-only 降级分支）
 * - 「任务生成」emit submit（回写 MySQL coa_override_json 同行覆盖）；
 *   「下发任务」emit dispatch（本期无人协同平台接口：若有未保存修改先
 *   PUT override 定稿，成功提示已下发）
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
  dispatch: [plan: SimulationApi.CoaStructuredPlan, dirty: boolean];
  submit: [SimulationApi.CoaStructuredPlan];
}>();

const open = defineModel<boolean>('open', { default: false });

// ============ 知识库 + 战术库（下拉选项来源；module-level 缓存复用） ============
const { knowledge, tactics } = useKnowledge();

const unitOptions = computed(() => knowledge.value?.units ?? []);
const capabilityNames = computed(() =>
  Object.keys(knowledge.value?.capabilities ?? {}),
);
const tacticOptions = computed(() => tactics.value ?? []);

/** 战术 id → 条目（详情展示与展示串回填） */
const tacticById = computed(() => {
  const m: Record<string, SimulationApi.Tactic> = {};
  for (const t of tacticOptions.value) m[t.tactic_id] = t;
  return m;
});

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

/** 单目标软杀伤条目上限（防呆非业务约束：operator 原方案单条，人工扩展允多条） */
const MAX_SOFT_KILLS = 4;

/** 战术多选上限（对齐 backend MAX_TACTICS_PER_TARGET） */
const MAX_TACTICS = 3;

/** 归一化软杀伤为数组（backend 归一层恒多条；防御历史帧残留） */
function normalizeSoftKills(
  tp: SimulationApi.TargetPlanItem,
): SimulationApi.SoftKillAllocation[] {
  return Array.isArray(tp.soft_kills) ? tp.soft_kills : [];
}

// ============ 编辑态数据（初值 = override ?? structured 深拷贝） ============

const editablePlan = ref<null | SimulationApi.CoaStructuredPlan>(null);

/** 打开时的初始快照 JSON（dirty 判定基准） */
let initialJson = '';

/** 深拷贝初值：override 优先（指挥员上次修改），否则 structured 原方案 */
function resetEditable() {
  const src = props.coa?.override ?? props.coa?.structured ?? null;
  if (!src) {
    editablePlan.value = null;
    initialJson = '';
    return;
  }
  editablePlan.value = JSON.parse(JSON.stringify(src)) as SimulationApi.CoaStructuredPlan;
  for (const tp of editablePlan.value.targets ?? []) {
    // 软杀伤统一多条模型（override 只存 soft_kills，防双字段并存漂移）
    tp.soft_kills = normalizeSoftKills(tp);
    tp.tactic_ids = tp.tactic_ids ?? [];
  }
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

// ============ diff 标识（与 structured 原方案对比，按 tid 匹配目标） ============

const structuredTargets = computed(() => props.coa?.structured?.targets ?? []);

function origPlan(tid: string): SimulationApi.TargetPlanItem | undefined {
  return structuredTargets.value.find((p) => p.tid === tid);
}

function curPlan(tid: string): SimulationApi.TargetPlanItem | undefined {
  return editablePlan.value?.targets.find((p) => p.tid === tid);
}

/** 软杀伤行字段是否被修改（orig 经归一化按索引比较；新增行整体标 modified） */
function softKillsModified(tid: string, idx: number, key: string): boolean {
  const orig = normalizeSoftKills(origPlan(tid) ?? ({ tid } as SimulationApi.TargetPlanItem));
  const cur = curPlan(tid)?.soft_kills?.[idx];
  if (!cur) return false;
  const o = orig[idx];
  if (!o) return true; // 新增行整体标 modified
  return o[key as keyof typeof o] !== cur[key as keyof typeof cur];
}

/** 拦截层行字段是否被修改（行数变化→新行整体标 modified；按索引比较） */
function layerModified(tid: string, idx: number, key: string): boolean {
  const origLayers = origPlan(tid)?.intercept_layers ?? [];
  const cur = curPlan(tid)?.intercept_layers?.[idx];
  if (!cur) return false;
  const orig = origLayers[idx];
  if (!orig) return true; // 新行整体标 modified
  return orig[key as keyof typeof orig] !== cur[key as keyof typeof cur];
}

/** 目标整体是否有任何修改（头部角标「已修改」） */
function targetModified(tid: string): boolean {
  const orig = origPlan(tid);
  const cur = curPlan(tid);
  if (!orig || !cur) return Boolean(cur);
  if ((orig.tactic_ids ?? []).join(',') !== (cur.tactic_ids ?? []).join(',')) {
    return true;
  }
  const origSkLen = normalizeSoftKills(orig).length;
  const curSkLen = (cur.soft_kills ?? []).length;
  if (origSkLen !== curSkLen) return true;
  for (let i = 0; i < curSkLen; i++) {
    for (const key of ['unit_name', 'capability', 'launch_t_s']) {
      if (softKillsModified(tid, i, key)) return true;
    }
  }
  const origLen = (orig.intercept_layers ?? []).length;
  const curLen = (cur.intercept_layers ?? []).length;
  if (origLen !== curLen) return true;
  for (let i = 0; i < curLen; i++) {
    for (const key of ['layer', 'unit_name', 'capability', 'launch_t_s', 'intercept_t_s']) {
      if (layerModified(tid, i, key)) return true;
    }
  }
  return false;
}

// ============ 校验（列入处置目标 ≥1 战术，行内红字 + 提交按钮禁用） ============

/** 与 backend 归一层同口径：仅监视/跳过目标（我方平台等）无处置行动，不强制战术 */
function needsTactics(tp: SimulationApi.TargetPlanItem): boolean {
  return !(tp.monitor_only || (tp.skip_reason ?? '').trim());
}

function tacticsMissing(tid: string): boolean {
  const cur = curPlan(tid);
  if (!cur) return false;
  return needsTactics(cur) && (cur.tactic_ids?.length ?? 0) === 0;
}

const tacticsInvalid = computed(() =>
  (editablePlan.value?.targets ?? []).some((tp) => needsTactics(tp) && (tp.tactic_ids?.length ?? 0) === 0),
);

// ============ 编辑操作 ============

/** 战术多选变更：同步展示串（标题按 id 回填，与 backend 归一层同口径） */
function onTacticsChange(tp: SimulationApi.TargetPlanItem) {
  if (tp.tactic_ids && tp.tactic_ids.length > MAX_TACTICS) {
    tp.tactic_ids = tp.tactic_ids.slice(0, MAX_TACTICS);
  }
  tp.tactics = (tp.tactic_ids ?? [])
    .map((id) => tacticById.value[id]?.title ?? '')
    .filter(Boolean)
    .join('+');
}

function addLayer(tid: string) {
  const tp = curPlan(tid);
  if (!tp || (tp.intercept_layers ?? []).length >= MAX_LAYERS) return;
  tp.intercept_layers = tp.intercept_layers ?? [];
  tp.intercept_layers.push({
    capability: '',
    distance_km: 0,
    intercept_t_s: 0,
    layer: 1,
    layer_name: LAYER_NAMES[1],
    launch_t_s: 0,
    pk_effective: 0,
    reason: '',
    unit_name: '',
    unit_uid: '',
  });
}

function removeLayer(tid: string, idx: number) {
  const tp = curPlan(tid);
  if (!tp) return;
  tp.intercept_layers?.splice(idx, 1);
}

/** 添加软杀伤条目（多条模型；超上限静默不添，按钮已同步 disabled） */
function addSoftKill(tid: string) {
  const tp = curPlan(tid);
  if (!tp) return;
  tp.soft_kills = tp.soft_kills ?? [];
  if (tp.soft_kills.length >= MAX_SOFT_KILLS) return;
  tp.soft_kills.push({
    capability: '',
    distance_km: 0,
    intercept_t_s: 0,
    launch_t_s: 0,
    pk_effective: 0,
    unit_name: '',
    unit_uid: '',
  });
}

/** 删除软杀伤条目 */
function removeSoftKill(tid: string, idx: number) {
  curPlan(tid)?.soft_kills?.splice(idx, 1);
}

/** 提交前同步派生字段：layer→layer_name、unit_name→unit_uid（审计口径完整） */
function deriveFields() {
  for (const tp of editablePlan.value?.targets ?? []) {
    onTacticsChange(tp);
    for (const item of [...(tp.intercept_layers ?? []), ...(tp.soft_kills ?? [])]) {
      item.layer_name = LAYER_NAMES[item.layer ?? 0] ?? item.layer_name ?? '';
      item.unit_uid =
        unitOptions.value.find((u) => u.name === item.unit_name)?.uid ??
        item.unit_uid ??
        '';
    }
  }
}

function onSubmit() {
  if (!editablePlan.value || tacticsInvalid.value) return;
  deriveFields();
  emit('submit', editablePlan.value);
}

/** 下发任务（本期无人协同平台接口不实现：若有修改先 PUT 定稿，成功由
 * 父组件提示「已下发」；dirty=false 免 PUT 直接确认） */
function onDispatch() {
  if (!editablePlan.value || tacticsInvalid.value) return;
  if (dirty.value) deriveFields();
  emit('dispatch', editablePlan.value, dirty.value);
}

// ============ 展示态 ============

const showStructured = computed(
  () =>
    !props.generating &&
    !props.coa?.error &&
    (props.coa?.structured?.targets?.length ?? 0) > 0,
);

function fmtSec(v: null | number | undefined): string {
  return typeof v === 'number' && !Number.isNaN(v) ? `${Math.round(v)}s` : '-';
}

/** 拦截层只读 meta 行：距离/有效杀伤概率（小数→百分比） */
function fmtKm(v: null | number | undefined): string {
  return typeof v === 'number' && !Number.isNaN(v) ? `${v.toFixed(1)} km` : '-';
}

function fmtPk(v: null | number | undefined): string {
  return typeof v === 'number' && !Number.isNaN(v)
    ? `${(v * 100).toFixed(0)}%`
    : '-';
}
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
        方案生成中（规则底稿 + 智能体调整，约需十余秒）…
      </div>

      <template v-else-if="coa">
        <div v-if="coa.error" class="state error">{{ coa.error }}</div>
        <template v-else>
          <div v-if="coa.card" class="card-brief">
            <span class="mono brief-sid">态势 {{ coa.situation_id }}</span>
            <span class="mono">
              {{ coa.card.generated_at?.replace('T', ' ').slice(0, 19) }}
            </span>
            <span class="brief-headline">{{ coa.card.headline }}</span>
            <span class="brief-targets mono">
              {{ (coa.card.targets || []).map((t) => t.tid).join(' / ') }}
            </span>
          </div>

          <!-- 目标指令卡列表（targets-only 下发载荷；md 方案文本已废除） -->
          <template v-if="showStructured && editablePlan">
            <div class="edit-hint">
              直接修改各目标处置参数（下拉选择）；黄色高亮 = 与原方案不同；
              每目标须关联 1~{{ MAX_TACTICS }} 个战术，最多
              {{ MAX_LAYERS }} 层拦截（对齐算子硬约束）
            </div>

            <ElCollapse class="targets">
              <ElCollapseItem
                v-for="tp in editablePlan.targets"
                :key="tp.tid"
                :name="tp.tid"
              >
                <template #title>
                  <span class="tgt-title">
                    <span class="mono tid">{{ tp.tid }}</span>
                    <span v-if="tp.name" class="tgt-name">{{ tp.name }}</span>
                    <ElTag v-if="tp.monitor_only" size="small" type="info">
                      仅监视
                    </ElTag>
                    <ElTag
                      v-if="targetModified(tp.tid)"
                      size="small"
                      type="danger"
                      class="mod-tag"
                    >
                      已修改
                    </ElTag>
                  </span>
                </template>

                <!-- 战术关联（多选下拉；≥1 行内校验） -->
                <div class="tactics-block" :class="{ invalid: tacticsMissing(tp.tid) }">
                  <span class="tactics-label">关联战术</span>
                  <ElSelect
                    v-model="tp.tactic_ids"
                    multiple
                    size="small"
                    filterable
                    placeholder="选择战术（1~3 个）"
                    class="tactics-sel"
                    @change="onTacticsChange(tp)"
                  >
                    <ElOption
                      v-for="t in tacticOptions"
                      :key="t.tactic_id"
                      :label="`${t.tactic_id} ${t.title}`"
                      :value="t.tactic_id"
                    />
                  </ElSelect>
                  <span v-if="tacticsMissing(tp.tid)" class="tactics-err">
                    须关联至少 1 个战术
                  </span>
                  <span
                    v-else-if="!needsTactics(tp) && (tp.tactic_ids?.length ?? 0) === 0"
                    class="tactics-optional"
                  >
                    不列入处置，无需关联战术
                  </span>
                </div>
                <div
                  v-for="id in tp.tactic_ids ?? []"
                  :key="id"
                  class="tactic-detail"
                >
                  [{{ id }}] {{ tacticById[id]?.title }}：{{ tacticById[id]?.detail }}
                </div>

                <div v-if="tp.policy_note" class="policy-note">
                  策略：{{ tp.policy_note }}
                </div>
                <div v-if="tp.skip_reason" class="skip-reason">
                  {{ tp.skip_reason }}
                </div>

                <!-- monitor_only 目标：算法建议仅监视，指挥员仍可人工调整 -->
                <div v-if="tp.monitor_only" class="ro-hint">
                  算法建议仅监视跟踪；指挥员可人工调整处置资源
                </div>

                <!-- 行动序列（只读展示；编辑走 actions 字段的后续迭代） -->
                <template v-if="tp.actions?.length">
                  <div class="sec-title">行动序列</div>
                  <div
                    v-for="(a, ai) in tp.actions"
                    :key="a.action_id || ai"
                    class="action-line mono"
                  >
                    {{ a.action_id || `A${ai + 1}` }}｜{{ a.actor || '-' }}｜T+{{
                      fmtSec(a.time_offset)
                    }}｜{{ a.instruction || '-' }}
                  </div>
                </template>

                <!-- 警告查证行动（多条模型；添加按钮在标题行右侧） -->
                <div class="sec-title">
                  警告查证行动
                  <ElButton
                    size="small"
                    plain
                    class="add-btn"
                    :disabled="(tp.soft_kills?.length ?? 0) >= MAX_SOFT_KILLS"
                    @click="addSoftKill(tp.tid)"
                  >
                    添加行动
                  </ElButton>
                </div>
                <div
                  v-for="(sk, si) in tp.soft_kills"
                  :key="si"
                  class="row soft-row"
                >
                  <label class="fld" :class="{ modified: softKillsModified(tp.tid, si, 'unit_name') }">
                    <span class="fld-label">装备</span>
                    <ElSelect
                      v-model="sk.unit_name"
                      size="small"
                      filterable
                      allow-create
                      placeholder="选择/输入装备"
                      class="sel"
                    >
                      <ElOption
                        v-for="u in unitOptions"
                        :key="u.uid"
                        :label="u.name"
                        :value="u.name"
                      />
                    </ElSelect>
                  </label>
                  <label class="fld" :class="{ modified: softKillsModified(tp.tid, si, 'capability') }">
                    <span class="fld-label">战术</span>
                    <ElSelect
                      v-model="sk.capability"
                      size="small"
                      filterable
                      allow-create
                      placeholder="选择/输入能力"
                      class="sel"
                    >
                      <ElOption
                        v-for="c in capsForUnit(sk.unit_name)"
                        :key="c"
                        :label="c"
                        :value="c"
                      />
                    </ElSelect>
                  </label>
                  <label class="fld" :class="{ modified: softKillsModified(tp.tid, si, 'launch_t_s') }">
                    <span class="fld-label">实施(s)</span>
                    <ElInputNumber
                      v-model="sk.launch_t_s"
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
                    @click="removeSoftKill(tp.tid, si)"
                  >
                    −
                  </ElButton>
                </div>
                <div v-if="!(tp.soft_kills?.length)" class="empty-layers">
                  无警告查证条目（可「添加行动」分配装备）
                </div>

                <!-- 拦截处置梯次（每行一装备；最多 MAX_LAYERS 层） -->
                <div class="sec-title">
                  拦截处置梯次
                  <ElButton
                    size="small"
                    plain
                    class="add-btn"
                    :disabled="(tp.intercept_layers?.length ?? 0) >= MAX_LAYERS"
                    @click="addLayer(tp.tid)"
                  >
                    添加梯次
                  </ElButton>
                </div>
                <template
                  v-for="(layer, li) in tp.intercept_layers"
                  :key="li"
                >
                  <div class="row layer-row">
                    <label class="fld" :class="{ modified: layerModified(tp.tid, li, 'layer') }">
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
                    <label class="fld" :class="{ modified: layerModified(tp.tid, li, 'unit_name') }">
                      <span class="fld-label">装备类型</span>
                      <ElSelect
                        v-model="layer.unit_name"
                        size="small"
                        filterable
                        allow-create
                        placeholder="选择/输入装备"
                        class="sel"
                      >
                        <ElOption
                          v-for="u in unitOptions"
                          :key="u.uid"
                          :label="u.name"
                          :value="u.name"
                        />
                      </ElSelect>
                    </label>
                    <label class="fld" :class="{ modified: layerModified(tp.tid, li, 'capability') }">
                      <span class="fld-label">战术</span>
                      <ElSelect
                        v-model="layer.capability"
                        size="small"
                        filterable
                        allow-create
                        placeholder="选择/输入能力"
                        class="sel"
                      >
                        <ElOption
                          v-for="c in capsForUnit(layer.unit_name)"
                          :key="c"
                          :label="c"
                          :value="c"
                        />
                      </ElSelect>
                    </label>
                    <label class="fld" :class="{ modified: layerModified(tp.tid, li, 'launch_t_s') }">
                      <span class="fld-label">发射(s)</span>
                      <ElInputNumber
                        v-model="layer.launch_t_s"
                        size="small"
                        :min="0"
                        :step="10"
                        controls-position="right"
                        class="num"
                      />
                    </label>
                    <label class="fld" :class="{ modified: layerModified(tp.tid, li, 'intercept_t_s') }">
                      <span class="fld-label">交会(s)</span>
                      <ElInputNumber
                        v-model="layer.intercept_t_s"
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
                      @click="removeLayer(tp.tid, li)"
                    >
                      −
                    </ElButton>
                  </div>
                  <div class="layer-meta">
                    距离 {{ fmtKm(layer.distance_km) }} · 有效杀伤
                    {{ fmtPk(layer.pk_effective) }} · T+{{ fmtSec(layer.launch_t_s) }}
                    发射 / T+{{ fmtSec(layer.intercept_t_s) }} 交会
                    <template v-if="layer.feasible === false">
                      · ⚠ 不可行：{{ layer.reason || '未说明' }}
                    </template>
                  </div>
                </template>
                <div v-if="!(tp.intercept_layers?.length)" class="empty-layers">
                  无拦截处置梯次（可「添加梯次」分配装备）
                </div>
              </ElCollapseItem>
            </ElCollapse>
          </template>

          <!-- structured 缺失且非 error 帧（异常防御，正常链路不可达） -->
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
        :disabled="submitting || dispatching || tacticsInvalid"
        @click="onSubmit"
      >
        任务生成
      </ElButton>
      <ElButton
        size="small"
        type="success"
        :loading="dispatching"
        :disabled="submitting || dispatched || tacticsInvalid"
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

.edit-hint {
  padding: 6px 10px;
  margin-bottom: 8px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
  background: var(--el-fill-color-light);
  border-radius: 4px;
}

/* 战术关联块（多选下拉 + 行内校验红字） */
.tactics-block {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  padding: 6px 8px;
  margin-bottom: 4px;
  background: color-mix(in srgb, var(--el-color-primary) 3%, transparent);
  border-radius: 4px;
}

.tactics-block.invalid {
  background: color-mix(in srgb, var(--el-color-danger) 8%, transparent);
}

.tactics-label {
  flex-shrink: 0;
  font-size: 12px;
  font-weight: 700;
  color: var(--el-color-primary);
}

.tactics-sel {
  min-width: 360px;
  flex: 1;
}

.tactics-err {
  font-size: 12px;
  color: var(--el-color-danger);
}

.tactics-optional {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.tactic-detail {
  margin: 0 8px 2px;
  font-size: 11px;
  line-height: 1.7;
  color: var(--el-text-color-secondary);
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

.tgt-name {
  font-size: 13px;
  color: var(--el-text-color-primary);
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

.mono {
  font-family: 'Consolas', monospace;
}
</style>
