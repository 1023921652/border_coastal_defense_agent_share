<template>
  <div class="ba-v3-models-panel">
    <!-- header：标题 + 个人/企业切换 + 更新时间 + 刷新 -->
    <div class="ba-v3-models-header">
      <div class="ba-v3-models-header-title">
        <!-- 有 usage:enterprise scope 时可切个人/企业视图 -->
        <div v-if="enterpriseEnabled" class="ba-v3-models-seg">
          <button
            v-for="v in (['personal', 'enterprise'] as const)"
            :key="v"
            class="ba-v3-models-seg-btn"
            :class="{ active: view === v }"
            @click="view = v"
          >
            {{ v === 'personal' ? '个人' : '企业' }}
          </button>
        </div>
        <span v-else>模型用量</span>
        <span v-if="cur?.updated_at" class="ba-v3-models-updated">
          更新于 {{ fmtUpdated(cur.updated_at) }}
        </span>
      </div>
      <button class="ba-v3-models-refresh" :disabled="loading" @click="load">
        <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor"
             stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <path d="M21 12a9 9 0 1 1-2.64-6.36L21 8" />
          <path d="M21 3v5h-5" />
        </svg>
        刷新
      </button>
    </div>

    <div class="ba-v3-models-body">
      <!-- 加载骨架 -->
      <div v-if="loading && !cur" class="ba-v3-models-state">加载中…</div>

      <!-- 错误 + 重试 -->
      <div v-else-if="error" class="ba-v3-models-state">
        <div class="ba-v3-models-state-text">用量数据加载失败</div>
        <button class="ba-v3-models-retry" @click="load">重试</button>
      </div>

      <!-- 空态 -->
      <div v-else-if="!cur || cur.models.length === 0" class="ba-v3-models-state">
        <div class="ba-v3-models-state-icon">📈</div>
        <div class="ba-v3-models-state-text">暂无用量记录，开始对话后自动统计</div>
      </div>

      <template v-else>
        <!-- 汇总卡 -->
        <div class="ba-v3-models-summary">
          <div class="ba-v3-models-stat">
            <div class="ba-v3-models-stat-value">{{ fmtNum(cur.total.total_tokens) }}</div>
            <div class="ba-v3-models-stat-label">
              {{ view === 'enterprise' ? '全企业累计' : '累计' }} Tokens
            </div>
          </div>
          <div class="ba-v3-models-stat">
            <div class="ba-v3-models-stat-value">{{ fmtNum(cur.total.input_tokens) }}</div>
            <div class="ba-v3-models-stat-label">累计输入</div>
          </div>
          <div class="ba-v3-models-stat">
            <div class="ba-v3-models-stat-value">{{ fmtNum(cur.total.output_tokens) }}</div>
            <div class="ba-v3-models-stat-label">累计输出</div>
          </div>
          <div class="ba-v3-models-stat">
            <div class="ba-v3-models-stat-value">{{ fmtNum(cur.current_period.total_tokens) }}</div>
            <div class="ba-v3-models-stat-label">{{ periodLabel }} Tokens</div>
          </div>
        </div>

        <!-- 趋势卡：天/月/年三粒度切换 -->
        <div class="ba-v3-models-card">
          <div class="ba-v3-models-card-head">
            <div class="ba-v3-models-card-title">{{ trendTitle }}</div>
            <div class="ba-v3-models-seg ba-v3-models-seg-sm">
              <button
                v-for="g in (['day', 'month', 'year'] as const)"
                :key="g"
                class="ba-v3-models-seg-btn"
                :class="{ active: granularity === g }"
                @click="granularity = g"
              >
                {{ g === 'day' ? '天' : g === 'month' ? '月' : '年' }}
              </button>
            </div>
          </div>
          <div class="ba-v3-models-chart">
            <div
              v-for="p in cur.series"
              :key="p.period"
              class="ba-v3-models-chart-col"
              :title="`${p.period}：${p.total_tokens.toLocaleString()} tokens`"
            >
              <div class="ba-v3-models-chart-bar-wrap">
                <div
                  class="ba-v3-models-chart-bar"
                  :style="{ height: barHeight(p.total_tokens, maxPeriod) }"
                />
              </div>
              <div class="ba-v3-models-chart-label">{{ periodShort(p.period) }}</div>
            </div>
          </div>
        </div>

        <!-- 各模型明细 -->
        <div class="ba-v3-models-card">
          <div class="ba-v3-models-card-title">各模型用量</div>
          <div class="ba-v3-models-table">
            <div class="ba-v3-models-row ba-v3-models-row-head">
              <div class="col-model">模型</div>
              <div class="col-num">今日</div>
              <div class="col-num">累计总量</div>
              <div class="col-num">请求数</div>
              <div class="col-num">最近使用</div>
            </div>
            <template v-for="m in cur.models" :key="m.model">
              <div
                class="ba-v3-models-row ba-v3-models-row-data"
                :class="{ expanded: expandedModel === m.model }"
                @click="toggleExpand(m.model)"
              >
                <div class="col-model">
                  <div class="model-name">{{ m.model }}</div>
                  <div class="model-bar">
                    <div
                      class="model-bar-fill"
                      :style="{ width: pct(m.totals.total_tokens, cur.total.total_tokens) }"
                    />
                  </div>
                </div>
                <div class="col-num">
                  {{ view === 'enterprise' ? '—' : fmtNum(m.today.total_tokens) }}
                </div>
                <div class="col-num">
                  <div class="num-main">{{ fmtNum(m.totals.total_tokens) }}</div>
                  <div class="num-sub">入 {{ fmtNum(m.totals.input_tokens) }} /
                    出 {{ fmtNum(m.totals.output_tokens) }}</div>
                </div>
                <div class="col-num">{{ m.totals.requests }}</div>
                <div class="col-num">{{ fmtUpdated(m.last_used_at) || '—' }}</div>
              </div>
              <!-- 行展开：该模型同粒度趋势 -->
              <div v-if="expandedModel === m.model" class="ba-v3-models-row-detail">
                <div class="ba-v3-models-chart">
                  <div
                    v-for="p in m.series"
                    :key="p.period"
                    class="ba-v3-models-chart-col"
                    :title="`${p.period}：${p.total_tokens.toLocaleString()} tokens`"
                  >
                    <div class="ba-v3-models-chart-bar-wrap">
                      <div
                        class="ba-v3-models-chart-bar"
                        :style="{ height: barHeight(p.total_tokens, maxPeriodOf(m)) }"
                      />
                    </div>
                    <div class="ba-v3-models-chart-label">{{ periodShort(p.period) }}</div>
                  </div>
                </div>
              </div>
            </template>
          </div>
        </div>

        <!-- 用户用量排行（仅企业视图） -->
        <div v-if="view === 'enterprise' && ent" class="ba-v3-models-card">
          <div class="ba-v3-models-card-title">
            用户用量排行（{{ ent.user_count }} 人有记录）
          </div>
          <div class="ba-v3-models-table">
            <div class="ba-v3-models-row ba-v3-models-row-head ba-v3-models-row-users">
              <div class="col-model">用户</div>
              <div class="col-num">累计 Tokens</div>
              <div class="col-num">请求数</div>
              <div class="col-num">最近使用</div>
            </div>
            <div
              v-for="u in ent.top_users"
              :key="u.user_id"
              class="ba-v3-models-row ba-v3-models-row-users"
            >
              <div class="col-model">
                <div class="model-name">{{ u.username || `用户 ${u.user_id}` }}</div>
              </div>
              <div class="col-num">{{ fmtNum(u.total_tokens) }}</div>
              <div class="col-num">{{ u.requests }}</div>
              <div class="col-num">{{ fmtUpdated(u.last_used_at) || '—' }}</div>
            </div>
            <div v-if="ent.top_users.length === 0" class="ba-v3-models-empty-row">
              暂无用户用量记录
            </div>
          </div>
        </div>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useNotify } from '@/core/notify'
import { getEnterpriseTokenUsage, getTokenUsage } from '../../api'
import type {
  EnterpriseTokenUsageOut,
  Granularity,
  ModelUsage,
  TokenUsageOut,
} from '../../types'

const props = defineProps<{
  /** 企业视图开关与目标企业（app 层 Panel 依据 usage:enterprise scope 注入） */
  enterpriseUsage?: { enabled: boolean; enterpriseId: number }
}>()

const notify = useNotify()

type View = 'personal' | 'enterprise'
const view = ref<View>('personal')
const granularity = ref<Granularity>('day')

// 两视图各自缓存（切换粒度后重拉，切回视图不重复请求旧粒度数据）
const personal = ref<TokenUsageOut | null>(null)
const ent = ref<EnterpriseTokenUsageOut | null>(null)

const loading = ref(false)
const error = ref(false)
const expandedModel = ref<string | null>(null)

const enterpriseEnabled = computed(() => props.enterpriseUsage?.enabled === true)
// 两 DTO 共有字段：total / current_period / series / models / updated_at
const cur = computed<TokenUsageOut | EnterpriseTokenUsageOut | null>(() =>
  view.value === 'enterprise' ? ent.value : personal.value,
)

// 第 4 汇总卡 label 随粒度变化
const periodLabel = computed(() =>
  granularity.value === 'day' ? '本日' : granularity.value === 'month' ? '本月' : '本年',
)
const trendTitle = computed(() =>
  granularity.value === 'day' ? '近 14 天趋势'
    : granularity.value === 'month' ? '近 12 月趋势' : '历年趋势',
)

// 趋势柱状图刻度（当前视图 / 当前粒度的 series 最大值）
const maxPeriod = computed(() => {
  let mx = 0
  for (const p of cur.value?.series ?? []) mx = Math.max(mx, p.total_tokens)
  return mx
})

function maxPeriodOf(m: ModelUsage): number {
  let mx = 0
  for (const p of m.series) mx = Math.max(mx, p.total_tokens)
  return mx
}

// 图表 label：day 去年份（08-24）；month/year 原样（2026-08 / 2026）
function periodShort(p: string): string {
  return granularity.value === 'day' ? p.slice(5) : p
}

function barHeight(v: number, max: number): string {
  if (max <= 0) return '0%'
  return `${Math.max(2, Math.round((v / max) * 100))}%` // 有量但极小时保底 2% 可见
}

function pct(v: number, total: number): string {
  if (total <= 0) return '0%'
  return `${Math.round((v / total) * 100)}%`
}

// 紧凑数字：中文习惯（万 / 亿）
function fmtNum(n: number): string {
  if (n >= 1e8) return `${(n / 1e8).toFixed(2)} 亿`
  if (n >= 1e4) return `${(n / 1e4).toFixed(1)} 万`
  return n.toLocaleString()
}

// "2026-08-24 14:03:00+08:00" → "08-24 14:03"
function fmtUpdated(s: string | null): string {
  if (!s) return ''
  const m = /^(\d{4})-(\d{2}-\d{2}) (\d{2}:\d{2})/.exec(s)
  return m ? `${m[2]} ${m[3]}` : s
}

function toggleExpand(model: string): void {
  expandedModel.value = expandedModel.value === model ? null : model
}

async function load(): Promise<void> {
  loading.value = true
  error.value = false
  try {
    if (view.value === 'enterprise') {
      const eid = props.enterpriseUsage?.enterpriseId ?? 0
      if (eid <= 0) throw new Error('enterprise id missing')
      ent.value = await getEnterpriseTokenUsage(eid, granularity.value)
    } else {
      personal.value = await getTokenUsage(granularity.value)
    }
  } catch (e) {
    console.error('[ModelsPanel] load token usage failed:', e)
    error.value = true
    notify.error('模型用量加载失败', { category: 'system', code: 'models.usage.load_failed' })
  } finally {
    loading.value = false
  }
}

// 视图或粒度切换 → 重新加载
watch([view, granularity], () => {
  expandedModel.value = null
  load()
})

onMounted(load)
</script>

<style scoped lang="scss">
.ba-v3-models-panel {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
}

.ba-v3-models-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 16px;
  border-bottom: 1px solid var(--ba-card-border);
}

.ba-v3-models-header-title {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 14px;
  font-weight: 500;
  color: var(--ba-card-text);
}

.ba-v3-models-updated {
  font-size: 12px;
  font-weight: 400;
  color: var(--ba-card-muted);
}

// 分段切换（个人/企业、天/月/年共用）
.ba-v3-models-seg {
  display: inline-flex;
  border: 1px solid var(--ba-card-border);
  border-radius: 6px;
  overflow: hidden;
}

.ba-v3-models-seg-btn {
  background: transparent;
  border: none;
  color: var(--ba-card-muted);
  padding: 4px 12px;
  font-size: 12px;
  cursor: pointer;
  transition: all 0.15s ease;

  & + & {
    border-left: 1px solid var(--ba-card-border);
  }

  &.active {
    background: var(--ba-accent-brand, #3b82f6);
    color: #fff;
  }

  &:not(.active):hover {
    color: var(--ba-card-text);
  }
}

.ba-v3-models-seg-sm .ba-v3-models-seg-btn {
  padding: 2px 10px;
  font-size: 11px;
}

.ba-v3-models-refresh {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  background: transparent;
  border: 1px solid var(--ba-card-border);
  color: var(--ba-card-muted);
  padding: 4px 10px;
  border-radius: 4px;
  font-size: 12px;
  cursor: pointer;
  transition: all 0.15s ease;

  &:hover:not(:disabled) {
    border-color: var(--ba-button-plain-text-hover, var(--ba-accent-brand, #3b82f6));
    color: var(--ba-button-plain-text-hover, var(--ba-accent-brand, #3b82f6));
  }

  &:disabled {
    cursor: not-allowed;
    opacity: 0.6;
  }

  svg {
    flex-shrink: 0;
  }
}

.ba-v3-models-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.ba-v3-models-state {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  color: var(--ba-card-muted);
  font-size: 13px;
}

.ba-v3-models-state-icon {
  font-size: 40px;
}

.ba-v3-models-retry {
  background: transparent;
  border: 1px solid var(--ba-card-border);
  color: var(--ba-card-text);
  padding: 5px 18px;
  border-radius: 4px;
  font-size: 12px;
  cursor: pointer;

  &:hover {
    border-color: var(--ba-button-plain-text-hover, var(--ba-accent-brand, #3b82f6));
    color: var(--ba-button-plain-text-hover, var(--ba-accent-brand, #3b82f6));
  }
}

// 汇总卡
.ba-v3-models-summary {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 10px;
}

.ba-v3-models-stat {
  background: var(--ba-card-hover-bg);
  border: 1px solid var(--ba-card-border);
  border-radius: 8px;
  padding: 12px 14px;
}

.ba-v3-models-stat-value {
  font-size: 18px;
  font-weight: 600;
  color: var(--ba-card-text);
  margin-bottom: 4px;
}

.ba-v3-models-stat-label {
  font-size: 12px;
  color: var(--ba-card-muted);
}

.ba-v3-models-card {
  background: var(--ba-card-hover-bg);
  border: 1px solid var(--ba-card-border);
  border-radius: 8px;
  padding: 12px 14px;
}

.ba-v3-models-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 10px;
}

.ba-v3-models-card-title {
  font-size: 13px;
  font-weight: 500;
  color: var(--ba-card-text);
  margin-bottom: 10px;
}

.ba-v3-models-card-head .ba-v3-models-card-title {
  margin-bottom: 0;
}

// 迷你柱状图（纯 SCSS，无图表库依赖）
.ba-v3-models-chart {
  display: flex;
  align-items: flex-end;
  gap: 4px;
  height: 80px;
}

.ba-v3-models-chart-col {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  height: 100%;
}

.ba-v3-models-chart-bar-wrap {
  flex: 1;
  width: 100%;
  display: flex;
  align-items: flex-end;
  justify-content: center;
}

.ba-v3-models-chart-bar {
  width: 60%;
  max-width: 18px;
  min-height: 1px;
  border-radius: 2px 2px 0 0;
  background: var(--ba-accent-brand, #3b82f6);
  opacity: 0.75;
  transition: height 0.3s ease;
}

.ba-v3-models-chart-label {
  font-size: 10px;
  color: var(--ba-card-muted);
  margin-top: 4px;
  white-space: nowrap;
}

// 明细表（自定义 SCSS 表格，项目不用 el-table）
.ba-v3-models-table {
  display: flex;
  flex-direction: column;
}

.ba-v3-models-row {
  display: grid;
  grid-template-columns: minmax(140px, 2fr) 1fr 1.4fr 0.8fr 1.1fr;
  gap: 8px;
  align-items: center;
  padding: 9px 6px;
  border-bottom: 1px solid var(--ba-card-border);

  &:last-child,
  &:has(+ .ba-v3-models-row-detail) {
    border-bottom: none;
  }
}

// 用户排行行少一列（无「今日」）
.ba-v3-models-row-users {
  grid-template-columns: minmax(140px, 2fr) 1.4fr 0.8fr 1.1fr;
}

.ba-v3-models-row-head {
  font-size: 12px;
  color: var(--ba-card-muted);
  border-bottom: 1px solid var(--ba-card-border);
}

.ba-v3-models-row-data {
  cursor: pointer;
  border-radius: 4px;
  transition: background 0.12s ease;

  &:hover {
    background: var(--ba-card-tag-bg);
  }

  &.expanded {
    background: var(--ba-card-tag-bg);
  }
}

.ba-v3-models-empty-row {
  padding: 14px 6px;
  font-size: 12px;
  color: var(--ba-card-muted);
  text-align: center;
}

.col-model {
  min-width: 0;
}

.model-name {
  font-size: 13px;
  color: var(--ba-card-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.model-bar {
  margin-top: 5px;
  height: 3px;
  border-radius: 2px;
  background: var(--ba-card-tag-bg);
  overflow: hidden;
}

.model-bar-fill {
  height: 100%;
  border-radius: 2px;
  background: var(--ba-accent-brand, #3b82f6);
  opacity: 0.8;
}

.col-num {
  font-size: 13px;
  color: var(--ba-card-text);
  text-align: right;
  white-space: nowrap;
}

.num-sub {
  font-size: 11px;
  color: var(--ba-card-muted);
  margin-top: 2px;
}

.ba-v3-models-row-detail {
  padding: 10px 6px 14px;
  border-bottom: 1px solid var(--ba-card-border);
}
</style>
