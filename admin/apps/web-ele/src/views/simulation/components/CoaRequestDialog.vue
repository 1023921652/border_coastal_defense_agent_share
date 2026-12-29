<script lang="ts" setup>
import type { SimulationApi } from '#/api';

import { computed, ref, watch } from 'vue';

import {
  ElButton,
  ElCheckbox,
  ElCheckboxGroup,
  ElDialog,
  ElInput,
} from 'element-plus';

/**
 * 处置方案生成确认框：处置目标多选（按 uuid 列表请求，默认全选；每个
 * 目标各成一组独立调算子）；处置指令默认空、仅 placeholder 提示，值班员
 * 可填可留空（留空则按态势数据直接生成）；提交后禁用防连点（服务端
 * in-flight 去重双保险）。
 */
defineOptions({ name: 'CoaRequestDialog' });

const props = defineProps<{
  card: null | SimulationApi.SituationCard;
  submitting: boolean;
}>();

const emit = defineEmits<{
  submit: [payload: SimulationApi.CoaRequestParams];
}>();

const open = defineModel<boolean>('open', { default: false });

const SUGGESTIONS_MAX = 500;

const suggestions = ref('');
const selected = ref<string[]>([]);

watch(open, (v) => {
  if (!v) return;
  // 每次打开重置为空（清掉上一次会话残留），不预填任何系统文案
  suggestions.value = '';
  selected.value = props.card?.targets?.map((t) => t.uuid) ?? [];
});

const submitDisabled = computed(() => selected.value.length === 0);

function handleSubmit() {
  if (!props.card || submitDisabled.value) return;
  emit('submit', {
    suggestions: suggestions.value.trim().slice(0, SUGGESTIONS_MAX),
    targets: [...selected.value],
  });
}
</script>

<template>
  <ElDialog
    v-model="open"
    title="生成处置方案"
    width="560px"
    :close-on-click-modal="false"
    append-to-body
  >
    <div v-if="card" class="brief">
      <span class="mono">态势 #{{ card.situationId }}</span>
      <span class="headline">{{ card.headline }}</span>
    </div>
    <div class="field">
      <div class="label">处置目标（至少选一个）</div>
      <ElCheckboxGroup v-model="selected">
        <ElCheckbox
          v-for="t in card?.targets"
          :key="t.uuid"
          :value="t.uuid"
          :label="t.uuid"
        />
      </ElCheckboxGroup>
      <span v-if="!card?.targets?.length" class="muted">当前卡无目标</span>
    </div>
    <div class="field">
      <div class="label">处置指令（可选）</div>
      <ElInput
        v-model="suggestions"
        type="textarea"
        :rows="5"
        maxlength="500"
        resize="none"
        show-word-limit
        placeholder="填写人工处置指令（可留空，留空则按态势数据直接生成）"
      />
    </div>
    <template #footer>
      <ElButton :disabled="submitting" @click="open = false">取消</ElButton>
      <ElButton
        type="primary"
        :loading="submitting"
        :disabled="submitting || submitDisabled"
        @click="handleSubmit"
      >
        下发生成
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped>
.brief {
  display: flex;
  gap: 10px;
  align-items: baseline;
  padding: 8px 10px;
  margin-bottom: 12px;
  background: var(--el-fill-color-light);
  border-radius: 4px;
}

.brief .mono {
  font-family: 'Consolas', monospace;
  font-size: 12px;
  color: var(--el-color-primary);
}

.brief .headline {
  font-size: 13px;
  color: var(--el-text-color-primary);
}

.field {
  margin-bottom: 12px;
}

.label {
  margin-bottom: 6px;
  font-size: 13px;
  color: var(--el-text-color-primary);
}

.muted {
  font-size: 12px;
  color: var(--el-text-color-secondary);
}
</style>
