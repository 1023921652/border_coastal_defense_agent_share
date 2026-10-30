<script lang="ts" setup>
import type { SimulationApi } from '#/api';

import { computed } from 'vue';

import DOMPurify from 'dompurify';
import { ElDialog } from 'element-plus';
import { marked } from 'marked';

/**
 * 处置方案模态框：最新 coa_result 三态展示。
 * md 经 marked 解析 + DOMPurify 消毒后 v-html 渲染（产出为 LLM 文本，
 * 消毒防 prompt 注入 XSS；解析异常降级转义纯文本）；
 * error 帧红字降级；generating 显示中间态提示。
 */
defineOptions({ name: 'CoaDialog' });

const props = defineProps<{
  coa: null | SimulationApi.CoaResult;
  generating: boolean;
}>();

const open = defineModel<boolean>('open', { default: false });

const renderedHtml = computed(() => {
  const md = props.coa?.md || '';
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
    title="处置方案"
    width="720px"
    top="8vh"
    append-to-body
    :close-on-click-modal="false"
  >
    <div class="coa-body">
      <div v-if="generating" class="state generating">
        方案生成中（规则底稿 + 智能体润色，约需十余秒）…
      </div>

      <template v-else-if="coa">
        <div v-if="coa.error" class="state error">{{ coa.error }}</div>
        <template v-else>
          <div v-if="coa.card" class="card-brief">
            <span class="mono">
              {{ coa.card.generated_at?.replace('T', ' ').slice(0, 19) }}
            </span>
            <span class="brief-headline">{{ coa.card.headline }}</span>
            <span class="brief-targets mono">
              {{ (coa.card.targets || []).map((t) => t.tid).join(' / ') }}
            </span>
          </div>
          <!-- 内容已经 DOMPurify 消毒（见 renderedHtml），v-html 安全 -->
          <!-- eslint-disable-next-line vue/no-v-html -->
          <div class="md" v-html="renderedHtml"></div>
        </template>
      </template>

      <div v-else class="state empty">暂无处置方案</div>
    </div>
  </ElDialog>
</template>

<style scoped>
.coa-body {
  max-height: 65vh;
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

.brief-targets {
  color: var(--el-color-primary);
}

/* v-html 注入内容无 scope 属性，排版规则须经 :deep() 穿透；
   配色全部走 EP 主题变量，明暗主题自动适配 */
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

.mono {
  font-family: 'Consolas', monospace;
}
</style>
