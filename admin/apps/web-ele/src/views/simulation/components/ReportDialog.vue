<script lang="ts" setup>
import type { SimulationApi } from '#/api';

import { computed, ref, watch } from 'vue';

import DOMPurify from 'dompurify';
import {
  ElButton,
  ElDialog,
  ElInput,
  ElMessage,
  ElRate,
} from 'element-plus';
import { marked } from 'marked';

/**
 * 任务简报模态框（任务终结闭环）：report_result 三态展示 + 专家评审表单。
 *
 * - md 渲染（marked 解析 + DOMPurify 消毒防 prompt 注入 XSS，异常降级转义）
 * - error 帧红字降级
 * - 评审表单：1~5 星打分 + 可增删的纠错标注条目 + 总评文本域；
 *   提交 emit submit（POST report-review 同行覆盖 expert_review 列）
 */
defineOptions({ name: 'ReportDialog' });

const props = defineProps<{
  /** 评审提交中（按钮 loading 双锁） */
  submitting?: boolean;
  /** 当前展示的简报帧（null=暂无） */
  report: null | SimulationApi.ReportResult;
}>();

const emit = defineEmits<{
  submit: [SimulationApi.ReportReviewParams];
}>();

const open = defineModel<boolean>('open', { default: false });

// ============ 评审表单（弹框打开边沿重置；标注条目默认一条空行） ============

const score = ref(5);
const annotations = ref<string[]>([]);
const comment = ref('');

function addAnnotation() {
  annotations.value.push('');
}

function removeAnnotation(idx: number) {
  annotations.value.splice(idx, 1);
}

watch(open, (isOpen, wasOpen) => {
  if (isOpen && !wasOpen) {
    score.value = 5;
    annotations.value = [''];
    comment.value = '';
  }
});

function onSubmit() {
  const cleaned = annotations.value
    .map((s) => s.trim())
    .filter((s) => s.length > 0);
  if (score.value < 1) {
    ElMessage.warning('请先完成打分（1~5 星）');
    return;
  }
  emit('submit', { annotations: cleaned, comment: comment.value.trim(), score: score.value });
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
    title="任务简报 · 专家评审"
    width="760px"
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

          <!-- 专家评审表单（仅成功帧展示） -->
          <div class="review-form">
            <div class="review-title">专家评审</div>
            <div class="score-row">
              <span class="score-label">简报质量打分</span>
              <ElRate v-model="score" :max="5" clearable />
              <span class="mono score-num">{{ score }} / 5</span>
            </div>

            <div class="ann-title">
              纠错标注（对简报内容的具体更正意见）
              <ElButton
                size="small"
                plain
                class="add-btn"
                @click="addAnnotation"
              >
                添加标注
              </ElButton>
            </div>
            <div
              v-for="(_ann, idx) in annotations"
              :key="idx"
              class="ann-row"
            >
              <span class="mono ann-idx">{{ idx + 1 }}</span>
              <ElInput
                v-model="annotations[idx]"
                size="small"
                placeholder="例：三、执行过程纪实中拦截耗时与日志 KPI 不符"
                maxlength="200"
              />
              <ElButton
                size="small"
                type="danger"
                plain
                circle
                class="del-btn"
                title="删除该标注"
                :disabled="annotations.length <= 1"
                @click="removeAnnotation(idx)"
              >
                −
              </ElButton>
            </div>

            <div class="ann-title">总评</div>
            <ElInput
              v-model="comment"
              type="textarea"
              :rows="2"
              maxlength="500"
              show-word-limit
              placeholder="对本次任务处置与简报的总体评价（可留空）"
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
        :disabled="submitting"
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

.score-row {
  display: flex;
  gap: 10px;
  align-items: center;
  margin-bottom: 10px;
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
  display: flex;
  gap: 8px;
  align-items: center;
  margin: 8px 0 6px;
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
.ann-title .add-btn {
  margin-left: auto;
}

.ann-row {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-bottom: 6px;
}

.ann-idx {
  flex: none;
  width: 16px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
  text-align: center;
}

.del-btn {
  flex: none;
}

.mono {
  font-family: 'Consolas', monospace;
}
</style>
