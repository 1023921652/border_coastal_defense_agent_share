<script lang="ts" setup>
import type { SimulationApi } from '#/api';

import { computed, reactive, ref, watch } from 'vue';

import DOMPurify from 'dompurify';
import {
  ElButton,
  ElDialog,
  ElInput,
  ElMessage,
  ElOption,
  ElRadioButton,
  ElRadioGroup,
  ElRate,
  ElSelect,
} from 'element-plus';
import { marked } from 'marked';

import { getSituationCoaApi } from '#/api/core/simulation';

import { useKnowledge } from '../composables/useKnowledge';

/**
 * 任务简报模态框（任务终结闭环）：report_result 三态展示 + 专家方案合理性评审。
 *
 * - md 渲染（marked 解析 + DOMPurify 消毒防 prompt 注入 XSS，异常降级转义）
 * - error 帧红字降级
 * - 评审核心是**处置方案合理性**：逐目标判定 合理/不合理，不合理时展开
 *   结构化调整意见（建议战术多选 ≤3（战术库）/战术说明/装备执行建议）；
 *   方案数据优先取父组件内存态（props.plan，override ?? structured 实际
 *   下发版），miss 时 GET /agent/situation/{sid}/coa 兜底回读（刷新回看）
 * - 校验与后端 model_validator 同口径：判不合理必须至少一条意见，否则
 *   禁提交 + 行内红字；全量提交（reasonable 判定也落库）
 */
defineOptions({ name: 'ReportDialog' });

const props = defineProps<{
  /** 实际下发方案（override ?? structured；null=内存 miss，弹框内 GET 兜底） */
  plan: null | SimulationApi.CoaStructuredPlan;
  /** 当前展示的简报帧（null=暂无） */
  report: null | SimulationApi.ReportResult;
  /** 评审提交中（按钮 loading 双锁） */
  submitting?: boolean;
}>();

const emit = defineEmits<{
  submit: [SimulationApi.ReportReviewParams];
}>();

const open = defineModel<boolean>('open', { default: false });

// ============ 战术库（建议战术多选数据源，模块级单例缓存） ============

const { tactics } = useKnowledge();
const tacticOptions = computed(() => tactics.value ?? []);

// ============ 方案数据（内存优先，GET 兜底） ============

const planResolved = ref<null | SimulationApi.CoaStructuredPlan>(null);
const planLoading = ref(false);
const planError = ref('');

async function ensurePlan() {
  if (props.plan) {
    planResolved.value = props.plan;
    planError.value = '';
    return;
  }
  const sid = props.report?.situation_id;
  if (!sid) return;
  planLoading.value = true;
  planError.value = '';
  try {
    const ctx = await getSituationCoaApi(sid);
    planResolved.value = ctx.override ?? ctx.structured;
    if (!planResolved.value) {
      planError.value = '该态势无处置方案数据';
    }
  } catch {
    // 拦截器已弹错；此处给出可重试的错误态（方案是逐目标评审的前提）
    planError.value = '处置方案加载失败';
  } finally {
    planLoading.value = false;
  }
}

// ============ 评审表单（弹框打开边沿重置，全部目标默认合理） ============

interface TargetReviewForm {
  equipment_note: string;
  name: string;
  skip_reason: string;
  tactic_note: string;
  tactic_suggestion_ids: string[];
  tactics: string;
  tid: string;
  verdict: 'reasonable' | 'unreasonable';
}

const score = ref(5);
const comment = ref('');
const targetReviews = reactive<TargetReviewForm[]>([]);

function initReviews(plan: null | SimulationApi.CoaStructuredPlan) {
  targetReviews.splice(0);
  for (const tp of plan?.targets ?? []) {
    targetReviews.push({
      equipment_note: '',
      name: tp.name ?? '',
      skip_reason: tp.skip_reason ?? '',
      tactic_note: '',
      tactic_suggestion_ids: [],
      tactics: tp.tactics ?? '',
      tid: tp.tid,
      verdict: 'reasonable',
    });
  }
}

watch(open, (isOpen, wasOpen) => {
  if (isOpen && !wasOpen) {
    score.value = 5;
    comment.value = '';
    targetReviews.splice(0);
    planResolved.value = null;
    planError.value = '';
    void ensurePlan().then(() => initReviews(planResolved.value));
  }
});

// ============ 校验（与后端 model_validator 同口径） ============

function opinionMissing(tr: TargetReviewForm): boolean {
  return (
    tr.verdict === 'unreasonable' &&
    !(
      (tr.tactic_suggestion_ids?.length ?? 0) > 0 ||
      tr.tactic_note.trim() ||
      tr.equipment_note.trim()
    )
  );
}

const reviewInvalid = computed(() =>
  targetReviews.some((tr) => opinionMissing(tr)),
);

function onSuggestChange(tr: TargetReviewForm) {
  if ((tr.tactic_suggestion_ids?.length ?? 0) > 3) {
    tr.tactic_suggestion_ids = tr.tactic_suggestion_ids.slice(0, 3);
  }
}

function onSubmit() {
  if (score.value < 1) {
    ElMessage.warning('请先完成方案合理性打分（1~5 星）');
    return;
  }
  if (reviewInvalid.value) {
    ElMessage.warning('判「不合理」的目标须至少填写一条调整意见');
    return;
  }
  emit('submit', {
    comment: comment.value.trim(),
    score: score.value,
    target_reviews: targetReviews.map((tr) => ({
      equipment_note: tr.equipment_note.trim(),
      tactic_note: tr.tactic_note.trim(),
      tactic_suggestion_ids: tr.tactic_suggestion_ids ?? [],
      tid: tr.tid,
      verdict: tr.verdict,
    })),
  });
}

// ============ md 渲染（消毒 + 异常降级） ============

const renderedHtml = computed(() => {
  const md = props.report?.md || '';
  if (!md) return '';
  try {
    return DOMPurify.sanitize(marked.parse(md, { async: false }) as string);
  } catch {
    // marked 意外异常（极端输入）时降级为转义纯文本，保证内容可见
    return DOMPurify.sanitize(
      md.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('\n', '<br>'),
    );
  }
});
</script>

<template>
  <ElDialog
    v-model="open"
    title="任务简报 · 专家方案评审"
    width="860px"
    top="5vh"
    append-to-body
    :close-on-click-modal="false"
  >
    <div class="report-body">
      <template v-if="report">
        <div v-if="report.error" class="state error">{{ report.error }}</div>
        <template v-else>
          <div v-if="report.card" class="card-brief">
            <span class="mono brief-sid">态势 {{ report.situation_id }}</span>
            <span class="mono">
              {{ report.card.generated_at?.replace('T', ' ').slice(0, 19) }}
            </span>
            <span class="brief-headline">{{ report.card.headline }}</span>
          </div>
          <!-- 内容已经 DOMPurify 消毒（见 renderedHtml），v-html 安全 -->
          <!-- eslint-disable-next-line vue/no-v-html -->
          <div class="md" v-html="renderedHtml"></div>

          <!-- 专家评审（仅成功帧展示；核心是方案合理性逐目标评审） -->
          <div class="review-form">
            <div class="review-title">专家评审 · 处置方案合理性</div>

            <div v-if="planLoading" class="state">处置方案加载中…</div>
            <template v-else-if="planError">
              <div class="state error">{{ planError }}</div>
              <ElButton size="small" plain class="retry-btn" @click="ensurePlan()">
                重试加载
              </ElButton>
            </template>
            <template v-else>
              <div class="plan-hint">
                评审对象为实际下发的处置指令（指挥员修改版优先）：
                {{ targetReviews.length }} 个目标
              </div>

              <div
                v-for="tr in targetReviews"
                :key="tr.tid"
                class="tr-card"
                :class="{ bad: tr.verdict === 'unreasonable' }"
              >
                <div class="tr-head">
                  <span class="mono tr-tid">{{ tr.tid }}</span>
                  <span class="tr-name">{{ tr.name }}</span>
                  <span
                    class="tr-tactics"
                    :class="{ dim: !tr.tactics }"
                    :title="tr.tactics || tr.skip_reason"
                  >
                    {{ tr.tactics || '不列入处置' }}
                  </span>
                  <ElRadioGroup v-model="tr.verdict" size="small" class="tr-verdict">
                    <ElRadioButton value="reasonable">合理</ElRadioButton>
                    <ElRadioButton value="unreasonable">不合理</ElRadioButton>
                  </ElRadioGroup>
                </div>

                <div v-if="tr.verdict === 'unreasonable'" class="tr-opinions">
                  <div class="op-row">
                    <span class="op-label">建议战术</span>
                    <ElSelect
                      v-model="tr.tactic_suggestion_ids"
                      multiple
                      size="small"
                      filterable
                      placeholder="选择建议改用的战术（最多 3 个）"
                      class="op-select"
                      @change="onSuggestChange(tr)"
                    >
                      <ElOption
                        v-for="t in tacticOptions"
                        :key="t.tactic_id"
                        :label="`${t.tactic_id} ${t.title}`"
                        :value="t.tactic_id"
                      />
                    </ElSelect>
                  </div>
                  <ElInput
                    v-model="tr.tactic_note"
                    size="small"
                    maxlength="500"
                    placeholder="战术调整说明（例：应先封堵航线再警告驱离）"
                  />
                  <ElInput
                    v-model="tr.equipment_note"
                    size="small"
                    maxlength="500"
                    placeholder="装备执行建议（例：无人机提前 60s 前出侦察）"
                  />
                  <div v-if="opinionMissing(tr)" class="op-err">
                    判「不合理」须至少填写一条调整意见（建议战术 / 战术说明 / 装备建议）
                  </div>
                </div>
              </div>
            </template>

            <div class="score-row">
              <span class="score-label">方案合理性打分</span>
              <ElRate v-model="score" :max="5" clearable />
              <span class="mono score-num">{{ score }} / 5</span>
            </div>

            <div class="ann-title">总评</div>
            <ElInput
              v-model="comment"
              type="textarea"
              :rows="2"
              maxlength="1000"
              show-word-limit
              placeholder="对本次处置方案合理性的总体评价（可留空）"
            />
          </div>
        </template>
      </template>
      <div v-else class="state empty">暂无任务简报</div>
    </div>

    <template v-if="report && !report.error" #footer>
      <ElButton size="small" @click="open = false">关 闭</ElButton>
      <ElButton
        size="small"
        type="primary"
        :loading="submitting"
        :disabled="submitting || reviewInvalid || !planResolved"
        @click="onSubmit"
      >
        提交评审
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped>
.report-body {
  max-height: 70vh;
  overflow-y: auto;
}

.state {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  letter-spacing: 1px;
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

/* v-html 注入内容无 scope 属性，排版规则经 :deep() 穿透（同 CoaDialog） */
.md :deep(h1),
.md :deep(h2),
.md :deep(h3),
.md :deep(h4) {
  margin: 12px 0 6px;
  color: var(--el-color-primary);
  font-weight: 700;
}

.md :deep(h1) {
  font-size: 16px;
}

.md :deep(h2) {
  font-size: 15px;
}

.md :deep(h3) {
  font-size: 14px;
}

.md :deep(h4) {
  font-size: 13px;
}

.md :deep(:first-child) {
  margin-top: 0;
}

.md :deep(p) {
  margin: 4px 0;
  font-size: 13px;
  line-height: 1.8;
  color: var(--el-text-color-primary);
}

.md :deep(ul),
.md :deep(ol) {
  margin: 4px 0;
  padding-left: 22px;
}

.md :deep(li) {
  font-size: 13px;
  line-height: 1.8;
  color: var(--el-text-color-primary);
}

.md :deep(strong) {
  font-weight: 700;
  color: var(--el-text-color-primary);
}

.md :deep(code) {
  padding: 0 4px;
  font-family: 'Consolas', monospace;
  font-size: 12px;
  background: var(--el-fill-color-light);
  border-radius: 3px;
}

.md :deep(table) {
  margin: 6px 0;
  border-collapse: collapse;
}

.md :deep(th),
.md :deep(td) {
  padding: 3px 8px;
  font-size: 12px;
  border: 1px solid var(--el-border-color);
}

.md :deep(hr) {
  margin: 10px 0;
  border: none;
  border-top: 1px dashed var(--el-border-color);
}

/* 评审表单 */
.review-form {
  padding: 10px 12px;
  margin-top: 12px;
  background: var(--el-fill-color-lighter);
  border: 1px dashed var(--el-border-color);
  border-radius: 6px;
}

.review-title {
  margin-bottom: 8px;
  font-size: 13px;
  font-weight: 700;
  color: var(--el-color-primary);
  letter-spacing: 2px;
}

.retry-btn {
  height: 22px;
  padding: 0 8px;
  margin-top: 4px;
  font-size: 11px;
}

.plan-hint {
  margin-bottom: 8px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

/* 逐目标评审卡 */
.tr-card {
  padding: 8px 10px;
  margin-bottom: 6px;
  background: var(--el-bg-color);
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 5px;
}

.tr-card.bad {
  border-color: var(--el-color-danger-light-5);
}

.tr-head {
  display: flex;
  gap: 8px;
  align-items: center;
}

.tr-tid {
  flex: none;
  font-size: 12px;
  font-weight: 700;
  color: var(--el-color-primary);
}

.tr-name {
  flex: none;
  max-width: 160px;
  overflow: hidden;
  font-size: 12px;
  color: var(--el-text-color-primary);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tr-tactics {
  flex: 1;
  overflow: hidden;
  font-size: 11px;
  color: var(--el-text-color-regular);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tr-tactics.dim {
  color: var(--el-text-color-placeholder);
}

.tr-verdict {
  flex: none;
  margin-left: auto;
}

.tr-opinions {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 0 0;
  margin-top: 8px;
  border-top: 1px dashed var(--el-border-color-lighter);
}

.op-row {
  display: flex;
  gap: 8px;
  align-items: center;
}

.op-label {
  flex: none;
  font-size: 12px;
  color: var(--el-text-color-primary);
}

.op-select {
  flex: 1;
  min-width: 0;
}

.op-err {
  font-size: 12px;
  color: var(--el-color-danger);
}

.score-row {
  display: flex;
  gap: 10px;
  align-items: center;
  margin: 10px 0;
}

.score-label {
  font-size: 12px;
  color: var(--el-text-color-primary);
}

.score-num {
  font-size: 12px;
  color: var(--el-color-warning);
  font-weight: 700;
}

.ann-title {
  margin: 8px 0 6px;
  font-size: 12px;
  font-weight: 700;
  color: var(--el-text-color-primary);
  letter-spacing: 1px;
}

.mono {
  font-family: 'Consolas', monospace;
}
</style>
