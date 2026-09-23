<template>
  <div class="ba-v3-parse-result">
    <header class="ba-v3-parse-header">
      <h1 class="ba-v3-parse-title" :title="result.document_title">
        {{ result.document_title }}
      </h1>
      <div class="ba-v3-parse-meta">
        <span>{{ result.size_bytes.toLocaleString() }} 字符</span>
        <span class="dot">·</span>
        <span>{{ result.image_count }} 张图片</span>
      </div>
    </header>

    <!--
      v-html 渲染 MinerU 输出的 markdown（经 useDocumentMarkdown 转 HTML）：
      - 表格保留 MinerU 原生 <table> HTML
      - 图片引用已被替换为 base64 data URL
      - 安全约定：仅渲染 MinerU 后端可信输出（见 useDocumentMarkdown.ts 注释）
    -->
    <div class="ba-v3-parse-content" v-html="renderedHtml"></div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { renderDocumentMarkdown } from '../../composables/useDocumentMarkdown'
import type { DocumentRawPreviewResponse } from '../../types'

const props = defineProps<{ result: DocumentRawPreviewResponse }>()

/**
 * 把 markdown 内的图片引用（`images/{sha}.jpg` 等多种写法）替换为 base64 data URL。
 *
 * MinerU 不同 backend 输出路径写法不一致，覆盖常见 4 种：
 * - `images/{sha}.jpg`
 * - `images/{sha}.png`
 * - `{sha}.jpg`
 * - `./images/{sha}.jpg`
 */
const renderedHtml = computed(() => {
  let md = props.result.markdown
  for (const img of props.result.images) {
    const variants = [
      `(images/${img.sha}.jpg)`,
      `(images/${img.sha}.png)`,
      `(${img.sha}.jpg)`,
      `(./images/${img.sha}.jpg)`,
    ]
    for (const v of variants) {
      // 全局替换（同图可能被引用多次）；不用 regex 避免特殊字符转义问题
      md = md.split(v).join(`(${img.data_url})`)
    }
  }
  return renderDocumentMarkdown(md)
})
</script>

<style scoped lang="scss">
.ba-v3-parse-result {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.ba-v3-parse-header {
  padding-bottom: 12px;
  border-bottom: 1px solid var(--ba-card-border, rgba(255, 255, 255, 0.06));
}

.ba-v3-parse-title {
  margin: 0 0 4px 0;
  font-size: 18px;
  font-weight: 600;
  color: var(--ba-card-text);
  word-break: break-all;
}

.ba-v3-parse-meta {
  display: flex;
  gap: 6px;
  font-size: 12px;
  color: var(--ba-card-muted, rgba(255, 255, 255, 0.5));
  .dot {
    color: var(--ba-card-muted);
  }
}

/* markdown 渲染容器：基本排版，表格、图片自适应 */
.ba-v3-parse-content {
  font-size: 14px;
  line-height: 1.7;
  color: var(--ba-card-text);

  :deep(h1),
  :deep(h2),
  :deep(h3),
  :deep(h4) {
    margin: 1.4em 0 0.6em;
    color: var(--ba-card-text);
    font-weight: 600;
    line-height: 1.3;
  }
  :deep(h1) {
    font-size: 1.4em;
    padding-bottom: 0.3em;
    border-bottom: 1px solid var(--ba-card-border, rgba(255, 255, 255, 0.08));
  }
  :deep(h2) {
    font-size: 1.25em;
  }
  :deep(h3) {
    font-size: 1.1em;
  }
  :deep(p) {
    margin: 0.5em 0;
  }
  :deep(ul),
  :deep(ol) {
    padding-left: 1.5em;
    margin: 0.5em 0;
  }
  :deep(li) {
    margin: 0.25em 0;
  }
  :deep(table) {
    width: 100%;
    border-collapse: collapse;
    margin: 0.8em 0;
    font-size: 13px;
    overflow: hidden;
    border-radius: 4px;
  }
  :deep(th),
  :deep(td) {
    border: 1px solid var(--ba-card-border, rgba(255, 255, 255, 0.12));
    padding: 6px 10px;
    text-align: left;
    vertical-align: top;
  }
  :deep(th) {
    background: var(--ba-card-bg, rgba(255, 255, 255, 0.05));
    font-weight: 600;
    color: var(--ba-card-text, rgba(255, 255, 255, 0.95));
  }
  :deep(img) {
    max-width: 100%;
    height: auto;
    border-radius: 4px;
    margin: 0.5em 0;
    display: block;
  }
  :deep(code) {
    background: var(--ba-card-bg, rgba(255, 255, 255, 0.08));
    padding: 2px 6px;
    border-radius: 3px;
    font-size: 0.9em;
    font-family: 'Consolas', 'Monaco', monospace;
  }
  :deep(pre) {
    background: var(--ba-card-bg, rgba(0, 0, 0, 0.4));
    padding: 12px 14px;
    border-radius: 6px;
    overflow-x: auto;
    margin: 0.6em 0;
  }
  :deep(pre code) {
    background: transparent;
    padding: 0;
  }
  :deep(blockquote) {
    margin: 0.6em 0;
    padding: 0.4em 1em;
    border-left: 3px solid var(--ba-accent-brand, #3b82f6);
    background: var(--ba-card-bg, rgba(255, 255, 255, 0.03));
    color: var(--ba-card-muted, rgba(255, 255, 255, 0.7));
  }
  :deep(a) {
    color: var(--ba-accent-brand, #3b82f6);
    text-decoration: none;
    &:hover {
      text-decoration: underline;
    }
  }
}
</style>
