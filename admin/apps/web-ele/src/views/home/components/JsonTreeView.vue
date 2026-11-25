<script lang="ts" setup>
import { computed, ref } from 'vue';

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
      <span v-if="isLongText" class="jt-long" :class="{ 'is-open': expanded }">
        {{ expanded ? data : display }}
      </span>
      <template v-else>{{ display }}</template>
    </span>
    <span v-if="isLongText" class="jt-long-aside">
      <button class="jt-long-btn" type="button" @click="expanded = !expanded">
        {{ expanded ? '收起 ▴' : `展开全部（${data.length} 字）▾` }}
      </button>
      <button
        v-if="expanded"
        class="jt-long-btn"
        type="button"
        @click="copyFullText"
      >
        {{ copyState === 'ok' ? '已复制' : copyState === 'fail' ? '复制失败' : '复制' }}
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

/* 长文按钮列（右缘纵排）：flex 与长文分离——展开态长文滚动时按钮恒在
 * 右侧不被滚走；间距由容器 gap 接管 */
.jt-long-aside {
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
  align-items: flex-end;
}

.jt-long-btn {
  margin: 0;
  padding: 0 6px;
  font-family: monospace;
  font-size: 10px;
  color: rgba(0, 229, 255, 0.9);
  background: rgba(0, 229, 255, 0.08);
  border: 1px solid rgba(0, 229, 255, 0.25);
  border-radius: 3px;
  cursor: pointer;
}

.jt-long-btn:hover {
  color: #00e5ff;
  border-color: rgba(0, 229, 255, 0.6);
}

.jt-node {
  padding: 1px 0;
}
</style>
