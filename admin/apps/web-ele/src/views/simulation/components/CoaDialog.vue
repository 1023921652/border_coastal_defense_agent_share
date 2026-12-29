<script lang="ts" setup>
import type { SimulationApi } from '#/api';

import { computed, ref, watch } from 'vue';

import {
  ElButton,
  ElCollapse,
  ElCollapseItem,
  ElDialog,
  ElInput,
  ElInputNumber,
  ElOption,
  ElSelect,
  ElTag,
} from 'element-plus';

import { useKnowledge } from '../composables/useKnowledge';

/**
 * 处置方案模态框：最新 coa_result 帧三态展示 + 指挥员结构化编辑。
 *
 * - 帧为三键 {situationId, headline, targetPlans[]}（tasks 新契约：目标
 *   指令卡列表 = 逐任务 taskType/targetUuids/planText/equipments）
 * - 编辑面：headline 输入（1~60）+ 每 task 的 taskType 下拉（四枚举，label
 *   联动确定性映射）+ planText 文本域 + equipments 表格（类型/编码/域/
 *   数量，行增删；选择知识库装备自动联动编码与域）；初值 = 帧深拷贝，
 *   与初值不等处黄色高亮 diff 标识（按 targetUuids 匹配任务）
 * - error 帧红字降级；generating 显示中间态提示
 * - 「任务生成」emit dispatch（父组件：本地取号 taskId → POST
 *   /agent/coa-post 落库 + 回环推帧刷新大屏）
 */
defineOptions({ name: 'CoaDialog' });

const props = defineProps<{
  coa: null | SimulationApi.CoaResult;
  generating: boolean;
  /** 任务下发成功后的短暂展示态（按钮置「已下发」，父组件定时复位） */
  dispatched?: boolean;
  /** 任务下发提交中（按钮 loading） */
  dispatching?: boolean;
}>();

const emit = defineEmits<{
  dispatch: [plan: SimulationApi.CoaPlanPayload];
}>();

const open = defineModel<boolean>('open', { default: false });

// ============ 知识库（装备下拉选项来源；module-level 缓存复用） ============
const { knowledge } = useKnowledge();

const unitOptions = computed(() => knowledge.value?.units ?? []);

/** 知识库 domain（air|sea）→ 契约 domain（air|surface；operator 加载侧同映射） */
function toContractDomain(domain?: string): 'air' | 'surface' {
  return domain === 'air' ? 'air' : 'surface';
}

// ============ taskType 四枚举（backend TASK_TYPE_LABELS 镜像） ============

const TASK_TYPE_OPTIONS: Array<{ label: string; value: string }> = [
  { label: '拦截', value: 'intercept' },
  { label: '软杀伤', value: 'soft kill' },
  { label: '监视', value: 'monitor' },
  { label: '无', value: 'none' },
];

const DOMAIN_OPTIONS: Array<{ label: string; value: string }> = [
  { label: '空中', value: 'air' },
  { label: '水面', value: 'surface' },
];

function labelOfTaskType(taskType?: string): string {
  return (
    TASK_TYPE_OPTIONS.find((o) => o.value === taskType)?.label ??
    TASK_TYPE_OPTIONS[3]!.label
  );
}

// ============ 编辑态数据（初值 = 帧深拷贝） ============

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
      headline: src.headline ?? '',
      targetPlans: src.targetPlans ?? [],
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

/** 是否有未保存修改（任务生成时随定稿载荷一并下发） */
const dirty = computed(
  () =>
    Boolean(editablePlan.value) &&
    initialJson !== '' &&
    JSON.stringify(editablePlan.value) !== initialJson,
);

// ============ diff 标识（与初值帧对比，按 targetUuids 匹配任务项） ============

const initialTasks = computed(() => props.coa?.targetPlans ?? []);

function taskKey(t: SimulationApi.PlanTask): string {
  return (t.targetUuids ?? []).join(',');
}

function origTask(key: string): SimulationApi.PlanTask | undefined {
  return initialTasks.value.find((t) => taskKey(t) === key);
}

function curTask(key: string): SimulationApi.PlanTask | undefined {
  return editablePlan.value?.targetPlans?.find((t) => taskKey(t) === key);
}

/** 任务项字段（headline/taskType/planText）是否被修改 */
function taskFieldModified(key: string, field: string): boolean {
  const cur = curTask(key);
  if (!cur) return false;
  const orig = origTask(key);
  const origVal = orig ? orig[field as keyof typeof orig] : undefined;
  return origVal !== cur[field as keyof typeof cur];
}

/** 装备行字段是否被修改（行数变化→新行整体标 modified；按索引比较） */
function equipModified(
  key: string,
  idx: number,
  field: string,
): boolean {
  const origEquips = origTask(key)?.equipments ?? [];
  const cur = curTask(key)?.equipments?.[idx];
  if (!cur) return false;
  const orig = origEquips[idx];
  if (!orig) return true; // 新行整体标 modified
  return orig[field as keyof typeof orig] !== cur[field as keyof typeof cur];
}

/** 任务整体是否有任何修改（头部角标「已修改」） */
function taskModified(key: string): boolean {
  const cur = curTask(key);
  if (!cur) return false;
  const orig = origTask(key);
  if (!orig) return true;
  return JSON.stringify(orig) !== JSON.stringify(cur);
}

// ============ 编辑操作 ============

/** taskType 切换 → taskTypeLabel 确定性联动（禁 LLM 式自由发挥） */
function onTaskTypeChange(task: SimulationApi.PlanTask) {
  task.taskTypeLabel = labelOfTaskType(task.taskType);
}

/** 装备类型选择联动：知识库命中时自动带出编码（uid 类编码）与域 */
function onEquipTypeChange(eq: SimulationApi.EquipmentItem) {
  const unit = unitOptions.value.find(
    (u) => u.name === eq.equipmentType,
  );
  if (unit) {
    eq.equipmentTypeCode = unit.uid;
    eq.domain = toContractDomain(unit.domain);
  }
}

function addEquip(task: SimulationApi.PlanTask) {
  task.equipments = task.equipments ?? [];
  task.equipments.push({
    domain: 'surface',
    equipmentType: '',
    equipmentTypeCode: '',
    quantity: 1,
  });
}

function removeEquip(task: SimulationApi.PlanTask, idx: number) {
  task.equipments?.splice(idx, 1);
}

/** 任务生成（父组件：取号 taskId → POST /agent/coa-post） */
function onDispatch() {
  if (!editablePlan.value || !props.coa) return;
  emit('dispatch', {
    ...editablePlan.value,
    situationId: props.coa.situationId,
  });
}

// ============ 展示态 ============

const showStructured = computed(
  () =>
    !props.generating &&
    !props.coa?.error &&
    (props.coa?.targetPlans?.length ?? 0) > 0,
);

/** 帧内目标 uuid 展平去重（头部 brief 行） */
const frameUuids = computed(() => {
  const set = new Set<string>();
  for (const t of props.coa?.targetPlans ?? []) {
    for (const u of t.targetUuids ?? []) set.add(u);
  }
  return [...set];
});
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
        方案生成中（规则算子编排任务与装备，约需数秒）…
      </div>

      <template v-else-if="coa">
        <div v-if="coa.error" class="state error">{{ coa.error }}</div>
        <template v-else>
          <div class="card-brief">
            <span class="mono brief-sid">态势 {{ coa.situationId }}</span>
            <span class="brief-targets mono">
              {{ frameUuids.join(' / ') || '-' }}
            </span>
          </div>

          <!-- 任务卡列表（三键 targetPlans：逐任务编辑） -->
          <template v-if="showStructured && editablePlan">
            <div class="edit-hint">
              直接修改方案标题 / 任务类型 / 处置文本 / 装备数量（下拉选择）；
              黄色高亮 = 与原方案不同
            </div>

            <!-- 方案标题（headline 1~60） -->
            <label
              class="fld headline-fld"
              :class="{
                modified:
                  initialJson !== '' &&
                  JSON.stringify(editablePlan.headline ?? '') !==
                    JSON.stringify(coa.headline ?? ''),
              }"
            >
              <span class="fld-label">方案标题</span>
              <ElInput
                v-model="editablePlan.headline"
                size="small"
                maxlength="60"
                show-word-limit
                placeholder="方案标题（1~60 字）"
              />
            </label>

            <ElCollapse class="targets">
              <ElCollapseItem
                v-for="tp in editablePlan.targetPlans"
                :key="taskKey(tp)"
                :name="taskKey(tp)"
              >
                <template #title>
                  <span class="tgt-title">
                    <span class="mono tid">
                      {{ (tp.targetUuids ?? []).join(',') || '?' }}
                    </span>
                    <ElTag size="small" type="warning">
                      {{ tp.taskTypeLabel || labelOfTaskType(tp.taskType) }}
                    </ElTag>
                    <ElTag
                      v-if="taskModified(taskKey(tp))"
                      size="small"
                      type="danger"
                      class="mod-tag"
                    >
                      已修改
                    </ElTag>
                  </span>
                </template>

                <div class="row task-row">
                  <label
                    class="fld"
                    :class="{ modified: taskFieldModified(taskKey(tp), 'taskType') }"
                  >
                    <span class="fld-label">任务类型</span>
                    <ElSelect
                      :model-value="tp.taskType"
                      size="small"
                      class="sel sel-type"
                      @update:model-value="
                        (v: string) => {
                          tp.taskType = v as SimulationApi.PlanTask['taskType'];
                          onTaskTypeChange(tp);
                        }
                      "
                    >
                      <ElOption
                        v-for="opt in TASK_TYPE_OPTIONS"
                        :key="opt.value"
                        :label="opt.label"
                        :value="opt.value"
                      />
                    </ElSelect>
                  </label>
                </div>

                <!-- 任务级处置文本（planText 必填） -->
                <label
                  class="fld plan-text-fld"
                  :class="{ modified: taskFieldModified(taskKey(tp), 'planText') }"
                >
                  <span class="fld-label">处置文本</span>
                  <ElInput
                    v-model="tp.planText"
                    type="textarea"
                    :rows="4"
                    resize="none"
                    placeholder="任务级处置文本（威胁/策略/装备运用/时序）"
                  />
                </label>

                <!-- 装备清单（行增删；选择知识库装备联动编码与域） -->
                <div class="sec-title">
                  装备清单
                  <ElButton
                    size="small"
                    plain
                    class="add-btn"
                    @click="addEquip(tp)"
                  >
                    添加装备
                  </ElButton>
                </div>
                <div
                  v-for="(eq, ei) in tp.equipments"
                  :key="ei"
                  class="row equip-row"
                >
                  <label
                    class="fld"
                    :class="{
                      modified: equipModified(taskKey(tp), ei, 'equipmentType'),
                    }"
                  >
                    <span class="fld-label">类型</span>
                    <ElSelect
                      v-model="eq.equipmentType"
                      size="small"
                      filterable
                      allow-create
                      placeholder="选择/输入装备"
                      class="sel sel-equip"
                      @change="onEquipTypeChange(eq)"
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
                    :class="{
                      modified: equipModified(
                        taskKey(tp),
                        ei,
                        'equipmentTypeCode',
                      ),
                    }"
                  >
                    <span class="fld-label">编码</span>
                    <ElInput
                      v-model="eq.equipmentTypeCode"
                      size="small"
                      placeholder="UNIT-XX"
                      class="sel sel-code"
                    />
                  </label>
                  <label
                    class="fld"
                    :class="{
                      modified: equipModified(taskKey(tp), ei, 'domain'),
                    }"
                  >
                    <span class="fld-label">域</span>
                    <ElSelect
                      v-model="eq.domain"
                      size="small"
                      class="sel sel-domain"
                    >
                      <ElOption
                        v-for="opt in DOMAIN_OPTIONS"
                        :key="opt.value"
                        :label="opt.label"
                        :value="opt.value"
                      />
                    </ElSelect>
                  </label>
                  <label
                    class="fld"
                    :class="{
                      modified: equipModified(taskKey(tp), ei, 'quantity'),
                    }"
                  >
                    <span class="fld-label">数量</span>
                    <ElInputNumber
                      v-model="eq.quantity"
                      size="small"
                      :min="0"
                      :step="1"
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
                    title="删除该装备"
                    @click="removeEquip(tp, ei)"
                  >
                    −
                  </ElButton>
                </div>
                <div v-if="!(tp.equipments ?? []).length" class="empty-layers">
                  无装备条目（纯监视/软杀伤任务可空）
                </div>
              </ElCollapseItem>
            </ElCollapse>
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
        type="success"
        :loading="dispatching"
        :disabled="dispatched"
        :title="dirty ? '含未保存修改，将随本次任务一并定稿下发' : undefined"
        @click="onDispatch"
      >
        {{ dispatched ? '已下发' : '任务生成' }}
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

.task-row {
  background: color-mix(in srgb, var(--el-color-primary) 3%, transparent);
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

/* 方案标题 / 处置文本整行编辑（textarea 垂直排布） */
.headline-fld,
.plan-text-fld {
  display: flex;
  align-items: flex-start;
  margin-bottom: 8px;
}

.headline-fld .fld-label,
.plan-text-fld .fld-label {
  flex: none;
  padding-top: 5px;
}

.headline-fld :deep(.el-input),
.plan-text-fld :deep(.el-textarea) {
  flex: 1;
}

.sel {
  width: 150px;
}

.sel-type {
  width: 130px;
}

.sel-equip {
  width: 170px;
}

.sel-code {
  width: 130px;
}

.sel-domain {
  width: 100px;
}

.num {
  width: 100px;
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
