<script lang="ts" setup>
import { computed } from 'vue';

import HudShellPanel from './HudShellPanel.vue';

/**
 * V3 W1 态势 AI 研判（数据源=最新态势卡 card，取代已退役的主控调度
 * 智能体面板——现行直连研判链无主控激活，卡才是研判真相源）：
 * - AI 研判文案（synthesis.aiAssess 海防智能体四段结构：【全局态势】恒出，
 *   【轮间变化】【前兆预警】【预警抖动】记忆驱动有据才写）——按段名
 *   切段高亮渲染（橙色强调容器 + 段名 tag），W1 唯一主体；null=本轮
 *   智能体降级——占位文案，不打 AI 标签；
 * - headline 卡标题置顶；card null=尚无卡内部占位。
 */
defineOptions({ name: 'SituationAiPanel' });

const props = defineProps<{
  /** 最新态势卡（null=尚未推送） */
  card: null | SimulationApi_SituationCard;
  /** 航迹窗口无目标——盖「等待数据接入」空态层（与 card 缺席语义正交） */
  waiting?: boolean;
}>();

type SimulationApi_SituationCard =
  import('#/api').SimulationApi.SituationCard;

const aiAssess = computed(() => props.card?.synthesis?.aiAssess ?? null);

/** AI 研判段（【段名】切段；无段名标记→整段单无名段；空 text 段跳过） */
interface AiSegment {
  name: null | string;
  text: string;
}
const aiSegments = computed<AiSegment[]>(() => {
  const raw = aiAssess.value;
  if (!raw) return [];
  const matches = [...raw.matchAll(/【([^】]+)】/g)];
  if (matches.length === 0) {
    const text = raw.trim();
    return text ? [{ name: null, text }] : [];
  }
  const segs: AiSegment[] = [];
  const head = raw.slice(0, matches[0]?.index ?? 0).trim();
  if (head) segs.push({ name: null, text: head });
  matches.forEach((m, i) => {
    const start = (m.index ?? 0) + m[0]!.length;
    const end = i + 1 < matches.length ? matches[i + 1]?.index : raw.length;
    const text = raw.slice(start, end ?? raw.length).trim();
    if (text) segs.push({ name: m[1] ?? null, text });
  });
  return segs;
});
</script>

<template>
  <HudShellPanel
    id="W1"
    agent=""
    title="态势 AI 研判"
    :empty="waiting"
    empty-text="等待数据接入"
  >
    <div class="pane">
      <div v-if="!card" class="state-note">暂无态势卡</div>

      <template v-else>
        <!-- 卡标题（系统展示字段：智能体 AI 标题，失败轮为模板降级文案） -->
        <!-- <div class="headline" :title="card.headline">
          {{ card.headline || '——' }}
        </div> -->

        <!-- AI 研判高亮块（四段结构切段渲染；降级轮占位） -->
        <section v-if="aiSegments.length > 0" class="ai-block">
          <!-- <div class="ai-block__head">
            <span class="ai-badge">AI 研判</span>
          </div> -->
          <div v-for="(s, i) in aiSegments" :key="i" class="ai-seg">
            <i v-if="s.name" class="ai-seg__name">{{ s.name }}</i>
            <p class="ai-seg__text">{{ s.text }}</p>
          </div>
        </section>
        <div v-else class="state-note--inline">本轮 AI 研判不可用</div>
      </template>
    </div>
  </HudShellPanel>
</template>

<style scoped>
.pane {
  height: 100%;
  overflow-y: auto;
}

.state-note {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100%;
  font-size: 12px;
  letter-spacing: 3px;
  color: var(--txt-faint);
}

/* 降级占位（智能体降级轮，AI 块不渲染） */
.state-note--inline {
  padding: 10px 0;
  font-size: 11px;
  letter-spacing: 2px;
  color: var(--txt-faint);
  text-align: center;
}

/* 卡标题（置顶单行省略，title 悬浮全文） */
.headline {
  overflow: hidden;
  padding: 2px 0 6px;
  font-size: 13px;
  font-weight: 700;
  color: var(--cyan);
  text-overflow: ellipsis;
  white-space: nowrap;
  border-bottom: 1px solid rgba(0, 229, 255, 0.1);
}

/* AI 研判高亮块：左橙强调边 + 微渐变底 + 辉光——W1 唯一主体的视觉锚 */
.ai-block {
  margin-top: 8px;
  padding: 8px 10px;
  border: 1px solid rgba(255, 159, 67, 0.35);
  border-left: 3px solid var(--orange);
  background: linear-gradient(
    135deg,
    rgba(255, 159, 67, 0.1),
    rgba(255, 159, 67, 0.02) 60%
  );
  box-shadow: 0 0 14px rgba(255, 159, 67, 0.12);
}

.ai-block__head {
  margin-bottom: 6px;
}

/* AI 徽记：橙→红渐变实底深字（高亮突出） */
.ai-badge {
  padding: 1px 7px;
  font-size: 10px;
  font-weight: 900;
  letter-spacing: 1px;
  color: #0c0f1a;
  background: linear-gradient(120deg, var(--orange), #ff6b81);
  border-radius: 2px;
}

/* 研判段：段名小 tag + 段文同行跟随 */
.ai-seg {
  margin: 4px 0;
}

.ai-seg__name {
  display: inline-block;
  margin-right: 6px;
  padding: 0 5px;
  font-size: 10px;
  font-style: normal;
  font-weight: 700;
  color: var(--orange);
  border: 1px solid rgba(255, 159, 67, 0.5);
  border-radius: 2px;
  background: rgba(255, 159, 67, 0.1);
}

.ai-seg__text {
  display: inline;
  margin: 0;
  font-size: 11.5px;
  line-height: 1.8;
  color: var(--txt);
  white-space: pre-line;
}
</style>
