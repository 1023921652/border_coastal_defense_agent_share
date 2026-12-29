<script lang="ts" setup>
import { computed, ref } from 'vue';

import { renderMarkdown } from '#/utils/markdown';

/**
 * 递归 JSON 树（深色自绘）：对象/数组可折叠（数组默认折叠「×N」），
 * 数字青/字符串绿/布尔紫/null 灰；层级缩进线。
 */
defineOptions({ name: 'JsonTreeView' });

const props = withDefaults(
  defineProps<{
    data?: any;
    /** 深度（根=0；≥2 的容器默认折叠控体积） */
    depth?: number;
    /** 节点键名（根节点可空；数组项为 [i]） */
    label?: string;
  }>(),
  { data: undefined, depth: 0, label: '' },
);

const isArray = computed(() => Array.isArray(props.data));
const isObject = computed(
  () => !isArray.value && props.data !== null && typeof props.data === 'object',
);
const kind = computed(() => {
  if (props.data === null || props.data === undefined) return 'null';
  const t = typeof props.data;
  return t === 'number' || t === 'boolean' || t === 'string' ? t : 'other';
});

// 长文阈值：超过才算「长文」（收起态 200 字 + 4 行 clamp 预览，可展开全文）；
// 短文完整显示不截断
const LONG_TEXT_THRESHOLD = 200;

const isLongText = computed(
  () => typeof props.data === 'string' && props.data.length > LONG_TEXT_THRESHOLD,
);
const display = computed(() => {
  if (props.data === null) return 'null';
  if (props.data === undefined) return 'undefined';
  if (typeof props.data === 'string') {
    return props.data.length > LONG_TEXT_THRESHOLD
      ? `${props.data.slice(0, LONG_TEXT_THRESHOLD)}…`
      : props.data;
  }
  return String(props.data);
});
const fullText = computed(() =>
  typeof props.data === 'string' ? props.data : display.value,
);

const entries = computed<Array<[string, any]>>(() => {
  if (isArray.value) {
    return props.data.map((v: any, i: number) => [`[${i}]`, v]);
  }
  if (isObject.value) return Object.entries(props.data);
  return [];
});

/** 算子告警文案前缀 → 展示色调（精确前缀匹配防误伤；
 *  文案模板见 operator app/operators/synthesis.py 三类告警） */
const TONE_PREFIXES: Array<[string, string]> = [
  ['红色告警：', 'red'],
  ['橙色告警：', 'orange'],
  ['黄色告警：', 'yellow'],
  ['空域事件：', 'cyan'],
  ['海域事件：', 'cyan'],
  ['持续监视：', 'dim'],
];
const tone = computed(() => {
  if (typeof props.data !== 'string') return '';
  return TONE_PREFIXES.find(([p]) => props.data.startsWith(p))?.[1] ?? '';
});

/** md 渲染键名白名单：命中键的字符串值走 marked 渲染（AIMessage=LLM
 *  回复，payload 顶层平铺键即本组件 label）；扩展 ToolMessage 等只须加名 */
const MD_KEYS = new Set(['AIMessage']);

const isMarkdown = computed(
  () =>
    typeof props.data === 'string' &&
    props.data.length > 0 &&
    MD_KEYS.has(props.label),
);

const mdHtml = computed(() =>
  isMarkdown.value ? renderMarkdown(props.data) : '',
);

const open = ref(
  !isArray.value && props.depth < 2 && entries.value.length > 0,
);

const metaText = computed(() =>
  isArray.value ? `[×${entries.value.length}]` : `{${entries.value.length}}`,
);

const expanded = ref(false);
const copyState = ref<'idle' | 'ok' | 'fail'>('idle');

async function copyFullText() {
  try {
    await navigator.clipboard.writeText(props.data as string);
    copyState.value = 'ok';
  } catch {
    // 非安全上下文（http 内网）clipboard 不可用——降级提示不抛错
    copyState.value = 'fail';
  }
  window.setTimeout(() => (copyState.value = 'idle'), 1500);
}
</script>

<template>
  <span
    v-if="!isObject && !isArray"
    class="jt-val" :class="[`jt-val--${kind}`, tone ? `jt-tone--${tone}` : '']"
    :title="isLongText ? undefined : fullText"
  >
    <span v-if="label" class="jt-key">{{ label }}:</span>
    <span class="jt-body">
      <!-- md 字段（AIMessage）：marked 解析 + DOMPurify 消毒后 v-html
           （见 renderMarkdown，安全）；长文复用展开/复制按钮列。多行标签
           指令行贴不到 next-line 注释 → 块式 disable -->
      <!-- eslint-disable vue/no-v-html -->
      <span
        v-if="isMarkdown"
        class="jt-md"
        :class="isLongText ? (expanded ? 'is-open' : 'is-clamp') : ''"
        v-html="mdHtml"
      ></span>
      <!-- eslint-enable vue/no-v-html -->
      <span v-else-if="isLongText" class="jt-long" :class="{ 'is-open': expanded }">
        {{ expanded ? data : display }}
      </span>
      <template v-else>{{ display }}</template>
    </span>
    <span v-if="isLongText" class="jt-long-aside">
      <button
        class="jt-icon-btn"
        type="button"
        :aria-label="expanded ? '收起' : `展开全部（${data.length} 字）`"
        :title="expanded ? '收起' : `展开全部（${data.length} 字）`"
        @click="expanded = !expanded"
      >
        <!-- 展开=双 chevron 下 / 收起=双 chevron 上（lucide chevrons 线稿） -->
        <svg
          v-if="!expanded"
          fill="none"
          stroke="currentColor"
          stroke-linecap="round"
          stroke-linejoin="round"
          stroke-width="2.2"
          viewBox="0 0 24 24"
        >
          <path d="m7 6 5 5 5-5" />
          <path d="m7 13 5 5 5-5" />
        </svg>
        <svg
          v-else
          fill="none"
          stroke="currentColor"
          stroke-linecap="round"
          stroke-linejoin="round"
          stroke-width="2.2"
          viewBox="0 0 24 24"
        >
          <path d="m7 9 5-5 5 5" />
          <path d="m7 16 5-5 5 5" />
        </svg>
      </button>
      <button
        class="jt-icon-btn"
        type="button"
        :class="copyState === 'ok' ? 'is-ok' : copyState === 'fail' ? 'is-fail' : ''"
        :aria-label="
          copyState === 'ok'
            ? '已复制'
            : copyState === 'fail'
              ? '复制失败'
              : '复制全文'
        "
        :title="
          copyState === 'ok'
            ? '已复制'
            : copyState === 'fail'
              ? '复制失败'
              : '复制全文'
        "
        @click="copyFullText"
      >
        <!-- 复制=叠块（lucide copy）；成功态切 ✓（lucide check） -->
        <svg
          v-if="copyState !== 'ok'"
          fill="none"
          stroke="currentColor"
          stroke-linecap="round"
          stroke-linejoin="round"
          stroke-width="2.2"
          viewBox="0 0 24 24"
        >
          <rect width="14" height="14" x="8" y="8" rx="2" ry="2" />
          <path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2" />
        </svg>
        <svg
          v-else
          fill="none"
          stroke="currentColor"
          stroke-linecap="round"
          stroke-linejoin="round"
          stroke-width="2.2"
          viewBox="0 0 24 24"
        >
          <path d="M20 6 9 17l-5-5" />
        </svg>
      </button>
    </span>
  </span>

  <div v-else class="jt-node">
    <button class="jt-toggle" type="button" @click="open = !open">
      <span class="jt-arrow" :class="{ 'is-open': open }">▸</span>
      <span v-if="label" class="jt-key">{{ label }}:</span>
      <span class="jt-meta">{{ metaText }}</span>
    </button>
    <div v-if="open" class="jt-children">
      <template v-if="entries.length > 0">
        <JsonTreeView
          v-for="[k, v] in entries"
          :key="k"
          :data="v"
          :label="k"
          :depth="depth + 1"
        />
      </template>
      <span v-else class="jt-val jt-val--null">空</span>
    </div>
  </div>
</template>

<style scoped>
.jt-toggle {
  display: inline-flex;
  gap: 4px;
  align-items: center;
  padding: 0;
  font-family: monospace;
  font-size: 11px;
  color: rgba(230, 240, 255, 0.8);
  background: none;
  border: none;
  cursor: pointer;
}

.jt-toggle:hover .jt-key {
  color: #00e5ff;
}

.jt-arrow {
  display: inline-block;
  width: 10px;
  color: #00e5ff;
  transition: transform 0.12s ease;
}

.jt-arrow.is-open {
  transform: rotate(90deg);
}

.jt-key {
  color: rgba(0, 229, 255, 0.85);
}

.jt-meta {
  color: rgba(230, 240, 255, 0.4);
}

.jt-children {
  padding-left: 10px;
  border-left: 1px solid rgba(0, 229, 255, 0.12);
  margin-left: 4px;
}

/* 叶子键值三列 flex（key / 值 / 按钮）——值首行紧跟 key 同行，值列多行
 * 左对齐即悬挂缩进；每个键值独占一行（flex 容器块级，防对象属性并排
 * 挤在一行——alerts 多条告警挤行问题的根因） */
.jt-val {
  display: flex;
  align-items: flex-start;
  gap: 4px;
  font-family: monospace;
  font-size: 11px;
}

.jt-val .jt-key {
  flex-shrink: 0;
}

.jt-body {
  flex: 1;
  min-width: 0;
  word-break: break-all;
  white-space: pre-wrap; /* 多行值换行保留（含长文 md 段落空行） */
}

/* 告警/事件条目：左色条 + 文字着色（覆盖默认字符串绿） */
.jt-tone--red {
  padding-left: 6px;
  color: #ff4757;
  border-left: 2px solid rgba(255, 71, 87, 0.7);
}

.jt-tone--orange {
  padding-left: 6px;
  color: #ff9f43;
  border-left: 2px solid rgba(255, 159, 67, 0.7);
}

.jt-tone--yellow {
  padding-left: 6px;
  color: #ffd166;
  border-left: 2px solid rgba(255, 209, 102, 0.7);
}

.jt-tone--cyan {
  padding-left: 6px;
  color: #00e5ff;
  border-left: 2px solid rgba(0, 229, 255, 0.5);
}

.jt-tone--dim {
  padding-left: 6px;
  color: rgba(230, 240, 255, 0.55);
  border-left: 2px solid rgba(122, 147, 176, 0.4);
}

.jt-val .jt-key {
  margin-right: 4px;
}

.jt-val--number {
  color: #00e5ff;
}

.jt-val--string {
  color: #2ecc71;
}

.jt-val--boolean {
  color: #a55bea;
}

.jt-val--null {
  color: rgba(230, 240, 255, 0.35);
}

.jt-long {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 4;
  line-clamp: 4;
  overflow: hidden;
  white-space: pre-wrap; /* user_prompt 多行 md / synthesis_text 四段换行原样呈现 */
  word-break: break-all;
  vertical-align: top;
}

.jt-long.is-open {
  display: block;
  -webkit-line-clamp: unset;
  line-clamp: unset;
  max-height: 420px; /* 超长文本防撑爆右列 → 节点内滚动 */
  overflow-y: auto;
  margin: 2px 0;
  padding-right: 4px;
}

/* md 渲染容器（AIMessage）：块级接管 .jt-body 流，md 自管段落换行
 * （覆盖 pre-wrap）；长文交互与 .jt-long 同款（收起截断/展开内滚）。
 * v-html 插入内容无 scoped 属性 → 元素样式全走 :deep() */
.jt-md {
  display: block;
  flex: 1;
  min-width: 0;
  font-size: 11px;
  line-height: 1.55;
  color: rgba(230, 240, 255, 0.85);
  white-space: normal;
  word-break: break-word;
}

.jt-md.is-clamp {
  max-height: 72px;
  overflow: hidden;
  mask-image: linear-gradient(#000 55%, transparent); /* 截断处渐隐 */
}

.jt-md.is-open {
  max-height: 420px;
  overflow-y: auto;
  margin: 2px 0;
  padding-right: 4px;
}

.jt-md :deep(*) {
  margin: 0;
}

.jt-md :deep(ul),
.jt-md :deep(ol) {
  margin: 0 0 4px;
  padding-left: 18px;
}

.jt-md :deep(li) {
  margin: 1px 0;
}

.jt-md :deep(h1),
.jt-md :deep(h2),
.jt-md :deep(h3),
.jt-md :deep(h4),
.jt-md :deep(h5),
.jt-md :deep(h6) {
  margin: 6px 0 4px;
  font-size: 12px;
  font-weight: 700;
  color: #00e5ff;
}

.jt-md :deep(p) {
  margin: 0 0 4px;
}

.jt-md :deep(a) {
  color: #00e5ff;
}

.jt-md :deep(strong) {
  color: rgba(255, 255, 255, 0.95);
}

.jt-md :deep(blockquote) {
  margin: 2px 0 4px;
  padding: 1px 0 1px 8px;
  color: rgba(230, 240, 255, 0.6);
  border-left: 2px solid rgba(0, 229, 255, 0.45);
}

.jt-md :deep(code) {
  padding: 0 3px;
  font-family: monospace;
  font-size: 10.5px;
  color: #ffd166;
  background: #101b30;
  border-radius: 2px;
}

.jt-md :deep(pre) {
  margin: 2px 0 4px;
  padding: 6px 8px;
  overflow-x: auto;
  background: #0d1526;
  border: 1px solid rgba(0, 229, 255, 0.15);
  border-radius: 3px;
}

.jt-md :deep(pre code) {
  padding: 0;
  color: rgba(230, 240, 255, 0.85);
  background: none;
}

.jt-md :deep(table) {
  margin: 2px 0 4px;
  border-collapse: collapse;
}

.jt-md :deep(th),
.jt-md :deep(td) {
  padding: 2px 8px;
  font-size: 10.5px;
  border: 1px solid rgba(0, 229, 255, 0.25);
}

.jt-md :deep(th) {
  color: #00e5ff;
  background: rgba(0, 229, 255, 0.06);
}

/* 长文按钮列（右缘纵排）：flex 与长文分离——展开态长文滚动时按钮恒在
 * 右侧不被滚走；间距由容器 gap 接管 */
.jt-long-aside {
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
  align-items: flex-end;
}

/* 图标工具钮：默认半隐降噪，行 hover / 键盘焦点淡入；成功/失败反馈态
 * 强制可见（触屏无 hover 也可辨认点击，transition 即反馈） */
.jt-icon-btn {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  padding: 0;
  color: rgba(0, 229, 255, 0.75);
  background: rgba(0, 229, 255, 0.06);
  border: 1px solid rgba(0, 229, 255, 0.28);
  border-radius: 4px;
  cursor: pointer;
  opacity: 0.25;
  transition:
    opacity 0.15s ease,
    background 0.15s ease,
    border-color 0.15s ease,
    box-shadow 0.15s ease;
}

.jt-val:hover .jt-icon-btn,
.jt-icon-btn:focus-visible,
.jt-icon-btn.is-ok,
.jt-icon-btn.is-fail {
  opacity: 1;
}

.jt-icon-btn:hover {
  background: rgba(0, 229, 255, 0.16);
  border-color: rgba(0, 229, 255, 0.6);
  box-shadow: 0 0 8px rgba(0, 229, 255, 0.3);
}

.jt-icon-btn svg {
  width: 11px;
  height: 11px;
}

.jt-icon-btn.is-ok {
  color: #2ecc71;
  background: rgba(46, 204, 113, 0.12);
  border-color: rgba(46, 204, 113, 0.5);
}

.jt-icon-btn.is-fail {
  color: #ff4757;
  background: rgba(255, 71, 87, 0.12);
  border-color: rgba(255, 71, 87, 0.5);
}

.jt-node {
  padding: 1px 0;
}
</style>
