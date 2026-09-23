<template>
  <div class="ba-v3-search-panel">
    <!-- 顶部输入区 -->
    <div class="ba-v3-search-input-row">
      <!-- 左占位：与关闭按钮等宽（28px），让搜索框在剩余空间内视觉对称居中 -->
      <div class="ba-v3-search-input-spacer" aria-hidden="true"></div>
      <div class="ba-v3-search-input-wrap-flex">
        <svg
          class="ba-v3-search-input-icon"
          viewBox="0 0 24 24"
          aria-hidden="true"
          focusable="false"
        >
          <circle cx="11" cy="11" r="8" />
          <line x1="21" y1="21" x2="16.65" y2="16.65" />
        </svg>
        <input
          id="ba-v3-search-input"
          ref="inputRef"
          v-model="keyword"
          class="ba-v3-search-input"
          type="text"
          maxlength="64"
          placeholder="搜索文档与历史消息..."
          autocomplete="off"
          spellcheck="false"
          role="combobox"
          :aria-expanded="searchState !== 'idle'"
          aria-controls="ba-v3-search-results"
          aria-autocomplete="list"
          :aria-activedescendant="
            activeIndex >= 0 ? `ba-v3-search-result-${activeIndex}` : undefined
          "
          :disabled="jumpState === 'jumping'"
          @keydown="onInputKeydown"
        />
        <button
          v-if="keyword"
          class="ba-v3-search-clear"
          title="清空"
          aria-label="清空关键字"
          @click="keyword = ''"
        >
          <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
            <line x1="18" y1="6" x2="6" y2="18" />
            <line x1="6" y1="6" x2="18" y2="18" />
          </svg>
        </button>
      </div>
      <button
        class="ba-v3-search-close"
        title="关闭（Esc）"
        aria-label="关闭"
        @click="ui.setView('chat')"
      >
        <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
          <line x1="18" y1="6" x2="6" y2="18" />
          <line x1="6" y1="6" x2="18" y2="18" />
        </svg>
      </button>
    </div>

    <!-- 来源复选框行：勾选几项搜几项（聊天记录 / 全文 / 语义），选择持久化 localStorage -->
    <div class="ba-v3-search-sources" role="group" aria-label="搜索来源">
      <label
        v-for="s in SOURCE_OPTIONS"
        :key="s.key"
        class="ba-v3-search-source-pill"
        :class="{ checked: sources[s.key] }"
      >
        <input
          type="checkbox"
          :checked="sources[s.key]"
          @change="toggleSource(s.key)"
        />
        <span class="ba-v3-search-source-dot" aria-hidden="true"></span>
        <span>{{ s.label }}</span>
      </label>
    </div>

    <!-- 结果列表区 -->
    <div class="ba-v3-search-results" role="listbox" aria-label="搜索结果">
      <!-- idle 态：有搜索历史时显示「最近搜索」+ 清空入口；无历史时退化为空态引导 -->
      <div v-if="searchState === 'idle'" class="ba-v3-search-idle">
        <template v-if="searchHistory.length">
          <div class="ba-v3-search-history-header">
            <span class="ba-v3-search-history-title">最近搜索</span>
            <button
              class="ba-v3-search-history-clear-btn"
              title="清空全部搜索记录"
              aria-label="清空全部搜索记录"
              @click="confirmClear"
            >
              <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
                <polyline points="3 6 5 6 21 6" />
                <path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" />
                <path d="M10 11v6" />
                <path d="M14 11v6" />
                <path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2" />
              </svg>
              <span>清空</span>
            </button>
          </div>
          <div class="ba-v3-search-history-list">
            <button
              v-for="h in searchHistory"
              :key="h.keyword"
              class="ba-v3-search-history-chip"
              :title="`搜索「${h.keyword}」`"
              @click="applyHistoryKeyword(h.keyword)"
            >
              <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
                <circle cx="12" cy="12" r="10" />
                <polyline points="12 6 12 12 16 14" />
              </svg>
              <span class="ba-v3-search-history-chip-text">{{ h.keyword }}</span>
            </button>
          </div>
        </template>
        <div v-else-if="!hasAnySource" class="ba-v3-search-hint">
          <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
            <rect x="3" y="3" width="18" height="18" rx="2" />
            <polyline points="9 12 15 12" />
          </svg>
          <span>请至少选择一种搜索来源</span>
        </div>
        <div v-else class="ba-v3-search-hint">
          <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
            <circle cx="11" cy="11" r="8" />
            <line x1="21" y1="21" x2="16.65" y2="16.65" />
          </svg>
          <span>输入关键字检索文档与历史消息</span>
        </div>
      </div>
      <div v-else-if="searchState === 'searching'" class="ba-v3-search-status">
        <span class="ba-v3-spinner-sm" aria-hidden="true" />
        <span>搜索中...</span>
      </div>
      <div
        v-else-if="searchState === 'error'"
        class="ba-v3-search-status ba-v3-search-status-error"
        aria-live="polite"
      >
        {{ errorMessage }}
      </div>
      <div v-else-if="searchState === 'empty'" class="ba-v3-search-status">
        未找到匹配的结果
      </div>
      <template v-else>
        <!-- 部分来源失败的非阻塞警告条：成功来源的结果照常展示 -->
        <div
          v-if="sourceErrorList.length"
          class="ba-v3-search-source-errors"
          role="alert"
          aria-live="polite"
        >
          <div v-for="e in sourceErrorList" :key="e.source" class="ba-v3-search-source-error">
            {{ sourceLabel(e.source) }}失败：{{ e.message }}
          </div>
        </div>
        <div
          v-for="(r, i) in results"
          :id="`ba-v3-search-result-${i}`"
          :key="resultKey(r, i)"
          class="ba-v3-search-result"
          :class="{ active: i === activeIndex }"
          role="option"
          :aria-selected="i === activeIndex"
          :title="r.source !== 'chat' ? '点击展开/收起' : undefined"
          @click="onResultClick(r, i)"
          @mouseenter="activeIndex = i"
        >
          <!-- ===== 聊天记录条目 ===== -->
          <div v-if="r.source === 'chat'" class="ba-v3-search-result-main">
            <div class="ba-v3-search-result-meta">
              <span class="ba-v3-search-result-source src-chat">聊天记录</span>
              <span class="ba-v3-search-result-role" :class="`role-${r.item.role}`">
                {{ roleLabel(r.item.role) }}
              </span>
              <span
                class="ba-v3-search-result-score"
                title="关键词在消息中的命中次数"
              >
                命中 {{ r.rawScore }} 次
              </span>
              <span class="ba-v3-search-result-time">{{ fmtTime(r.item.created_at) }}</span>
            </div>
            <!-- content_snippet 来自后端，已注入 <mark>keyword</mark>；
                 useMarkdown.ts 已全局禁用 raw HTML，这里 v-html 仅信任后端 <mark>，
                 通过 CSS scoped :deep(mark) 限定样式，其他标签按文本展示 -->
            <div class="ba-v3-search-result-snippet" v-html="r.item.content_snippet"></div>
          </div>
          <button
            v-if="r.source === 'chat'"
            class="ba-v3-search-jump-btn"
            title="跳转到此处"
            aria-label="跳转到该消息"
            @click.stop="jumpTo(r.item.message_id)"
          >
            <span class="ba-v3-search-jump-label">跳转到此处</span>
            <svg viewBox="0 0 24 24" class="ba-v3-icon" aria-hidden="true" focusable="false">
              <polyline points="9 18 15 12 9 6" />
            </svg>
          </button>

          <!-- ===== 文档条目（全文 / 语义命中）：仅展示 + 下载，不跳转 ===== -->
          <div v-if="r.source !== 'chat'" class="ba-v3-search-result-main">
            <div class="ba-v3-search-result-meta">
              <span
                class="ba-v3-search-result-source"
                :class="r.source === 'fulltext' ? 'src-fulltext' : 'src-semantic'"
              >
                {{ sourceLabel(r.source) }}
              </span>
              <!-- 真实原始分展示：归一分会把组内首尾强制变 1.00/0.00（误导），仅排序用 -->
              <span
                class="ba-v3-search-result-score"
                :title="
                  r.source === 'semantic'
                    ? `语义相似度：${r.rawScore.toFixed(4)}（COSINE，0~1，越高越相关）`
                    : `BM25 相关度：${r.rawScore.toFixed(4)}（无界，越高越相关）`
                "
              >
                {{ r.rawScore.toFixed(2) }}
              </span>
              <!-- 展开/收起指示：与行点击 / Enter 等效联动 -->
              <span
                class="ba-v3-search-expand-hint"
                :class="{ open: isExpanded(r, i) }"
                aria-hidden="true"
              >
                <svg viewBox="0 0 24 24" focusable="false">
                  <polyline points="6 9 12 15 18 9" />
                </svg>
              </span>
            </div>
            <div class="ba-v3-search-result-docname" :title="r.doc.documentTitle">
              <span class="ba-v3-search-result-label">文档名：</span>
              <span class="ba-v3-search-result-docname-text">{{ r.doc.documentTitle }}</span>
            </div>
            <div
              class="ba-v3-search-result-content"
              :class="{ 'is-empty': !r.doc.searchContent }"
            >
              <span class="ba-v3-search-result-label">检索内容：</span>
              <!-- searchContent / fullContent 由 searchUtils.buildDocHit 生成：escapeHtml 后
                   包 <mark>，v-html 安全；收起态截窗 + 2 行钳制，展开态完整正文 -->
              <span
                v-if="r.doc.searchContent"
                class="ba-v3-search-result-content-text"
                :class="{ expanded: isExpanded(r, i) }"
                v-html="isExpanded(r, i) ? r.doc.fullContent : r.doc.searchContent"
              ></span>
              <span v-else>（无章节信息）</span>
            </div>
          </div>
          <button
            v-if="r.source !== 'chat'"
            class="ba-v3-search-jump-btn"
            :disabled="downloadingIds.has(r.doc.documentId)"
            :aria-busy="downloadingIds.has(r.doc.documentId)"
            title="下载文档 Markdown"
            aria-label="下载文档 Markdown"
            @click.stop="downloadDoc(r.doc)"
          >
            <span v-if="downloadingIds.has(r.doc.documentId)" class="ba-v3-spinner-sm" aria-hidden="true" />
            <span v-else class="ba-v3-search-jump-label">下载</span>
            <svg
              v-if="!downloadingIds.has(r.doc.documentId)"
              viewBox="0 0 24 24"
              class="ba-v3-icon"
              aria-hidden="true"
              focusable="false"
            >
              <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
              <polyline points="7 10 12 15 17 10" />
              <line x1="12" y1="15" x2="12" y2="3" />
            </svg>
          </button>
        </div>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, watch, nextTick, onMounted, onBeforeUnmount } from 'vue'
import { confirmBox } from '@/core/confirm-box'
import { useChatStore } from '@/modules/chat/store'
import { useNotify } from '@/core/notify'
import { useUiStore } from '@/core/stores/ui'
import { getAuthContext } from '@/core/auth-context'
import { useSearchHistoryStore } from '@/modules/chat/history/store'
import { searchMessages } from '@/modules/chat/api/history'
import { ApiError, friendlyMessage } from '@/core/errors/apiError'
import { saveBlobAs } from '@/core/utils/download'
import { fetchDocumentMarkdown, searchMineruFulltext, searchMineruSemantic } from '../api'
import {
  buildDocHit,
  countOccurrences,
  mergeAndSort,
  normalizeScores,
  stripMarkTags,
} from '../searchUtils'
import type { DocHit, MineruSearchHit, SourceKey, UnifiedItem } from '../types'
import type { SearchResultItem, SearchResultPage } from '@/modules/chat/types'

// ===== 状态机 =====
type SearchState = 'idle' | 'searching' | 'success' | 'empty' | 'error'
type JumpState = 'idle' | 'jumping' | 'success' | 'failed'

// ===== Reactive 状态 =====
const chat = useChatStore()
const ui = useUiStore()
const notify = useNotify()
const searchHistoryStore = useSearchHistoryStore()

const keyword = ref('')
const trimmedKeyword = computed(() => keyword.value.trim())
const searchState = ref<SearchState>('idle')
const jumpState = ref<JumpState>('idle')
const results = ref<UnifiedItem[]>([])
const errorMessage = ref('')
const activeIndex = ref(-1)
const searchHistory = computed(() => searchHistoryStore.history)

// ===== 搜索来源（三复选框：勾选几项搜几项）=====
const SOURCE_OPTIONS: Array<{ key: SourceKey; label: string }> = [
  { key: 'chat', label: '聊天记录' },
  { key: 'fulltext', label: '全文搜索' },
  { key: 'semantic', label: '语义搜索' },
]
const SOURCES_STORAGE_KEY = 'v3_search_sources'
const sources = reactive<Record<SourceKey, boolean>>(loadSources())
const hasAnySource = computed(() => sources.chat || sources.fulltext || sources.semantic)
// 部分来源失败（非阻塞）：成功来源结果照常展示，失败项以警告条提示
const sourceErrors = ref<Partial<Record<SourceKey, string>>>({})
const sourceErrorList = computed(() =>
  (Object.keys(sourceErrors.value) as SourceKey[]).map((s) => ({
    source: s,
    message: sourceErrors.value[s] ?? '',
  })),
)
// 文档下载防重入（按 documentId）+ 下载专属 AbortController 集（unmount 统一切断）
const downloadingIds = reactive(new Set<number>())
const downloadControllers = new Set<AbortController>()

// doc 条目展开态（key = resultKey；仅 doc 条目参与，chat 条目点击无操作）
const expandedKeys = reactive(new Set<string>())

function isExpanded(r: UnifiedItem, i: number): boolean {
  return r.source !== 'chat' && expandedKeys.has(resultKey(r, i))
}

function onResultClick(r: UnifiedItem, i: number): void {
  if (r.source === 'chat') return
  const key = resultKey(r, i)
  if (expandedKeys.has(key)) expandedKeys.delete(key)
  else expandedKeys.add(key)
}

function sourceLabel(s: SourceKey): string {
  return SOURCE_OPTIONS.find((o) => o.key === s)?.label ?? s
}

/** 从 localStorage 还原勾选；损坏 / 缺字段回退全选 */
function loadSources(): Record<SourceKey, boolean> {
  const fallback = { chat: true, fulltext: true, semantic: true }
  try {
    const raw = localStorage.getItem(SOURCES_STORAGE_KEY)
    if (!raw) return fallback
    const parsed = JSON.parse(raw) as Partial<Record<SourceKey, unknown>>
    return {
      chat: typeof parsed.chat === 'boolean' ? parsed.chat : true,
      fulltext: typeof parsed.fulltext === 'boolean' ? parsed.fulltext : true,
      semantic: typeof parsed.semantic === 'boolean' ? parsed.semantic : true,
    }
  } catch {
    return fallback
  }
}

/** 持久化勾选；全空状态不写入（避免下次打开默认全空） */
function persistSources(): void {
  if (!hasAnySource.value) return
  try {
    localStorage.setItem(SOURCES_STORAGE_KEY, JSON.stringify(sources))
  } catch (e) {
    console.warn('[HistorySearchPanel] persist sources failed:', e)
  }
}

function toggleSource(key: SourceKey): void {
  sources[key] = !sources[key]
  persistSources()
  // 勾选变化：清失败态并按当前关键字重新发起防抖搜索；无来源 / 无关键字则复位
  if (!hasAnySource.value || !trimmedKeyword.value) {
    abortAndReset()
    return
  }
  if (debounceTimer) clearTimeout(debounceTimer)
  debounceTimer = setTimeout(() => {
    debounceTimer = null
    void doSearch(trimmedKeyword.value)
  }, 300)
}

// ===== 并发治理 =====
let reqSeq = 0
let abortController: AbortController | null = null
let debounceTimer: ReturnType<typeof setTimeout> | null = null
let pendingJumpTimer: ReturnType<typeof setTimeout> | null = null

// ===== DOM 引用 =====
const inputRef = ref<HTMLInputElement | null>(null)

// ===== 工具函数 =====
function roleLabel(role: 'user' | 'assistant'): string {
  return role === 'user' ? '我' : '助手'
}

const timeFmt = new Intl.DateTimeFormat('zh-CN', {
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
})

function fmtTime(iso: string): string {
  try {
    return timeFmt.format(new Date(iso))
  } catch {
    return ''
  }
}

// ===== 防抖 + 关键字校验链 =====
watch(trimmedKeyword, (kw) => {
  if (jumpState.value === 'jumping') return

  if (debounceTimer) {
    clearTimeout(debounceTimer)
    debounceTimer = null
  }

  if (!kw || !hasAnySource.value) {
    // 关键字清空 或 未勾选任何来源：中断在途请求并复位（idle 空态给出引导）
    abortAndReset()
    return
  }

  if (kw.length > 64) {
    searchState.value = 'error'
    errorMessage.value = '关键字最长 64 字符'
    return
  }

  debounceTimer = setTimeout(() => {
    debounceTimer = null
    void doSearch(kw)
  }, 300)
})

// ===== 搜索请求（三来源并发：勾选几项搜几项）=====
async function doSearch(kw: string): Promise<void> {
  const threadId = getAuthContext().getThreadId()
  if (!threadId) {
    searchState.value = 'error'
    errorMessage.value = '会话未初始化，请重新登录'
    return
  }

  if (abortController) abortController.abort()
  abortController = new AbortController()

  const mySeq = ++reqSeq

  searchState.value = 'searching'
  errorMessage.value = ''
  sourceErrors.value = {}
  activeIndex.value = -1

  searchHistoryStore.add(kw)

  // 按勾选构建任务（共享同一 signal；类型各异故收窄到 Promise<unknown>）
  const tasks: Array<{ source: SourceKey; promise: Promise<unknown> }> = []
  if (sources.chat) {
    tasks.push({
      source: 'chat',
      promise: searchMessages(kw, threadId, {
        pageSize: 50,
        signal: abortController.signal,
      }),
    })
  }
  if (sources.fulltext) {
    tasks.push({
      source: 'fulltext',
      promise: searchMineruFulltext(kw, { signal: abortController.signal }),
    })
  }
  if (sources.semantic) {
    tasks.push({
      source: 'semantic',
      promise: searchMineruSemantic(kw, { signal: abortController.signal }),
    })
  }
  if (!tasks.length) {
    abortAndReset()
    return // 双保险（watch 已拦截全空勾选）
  }

  // allSettled：单路失败不拖垮其他来源（部分降级）
  const settled = await Promise.allSettled(tasks.map((t) => t.promise))
  if (mySeq !== reqSeq) return // 过期响应（含被 abort）：整体丢弃

  const chatItems: SearchResultItem[] = []
  const fulltextHits: MineruSearchHit[] = []
  const semanticHits: MineruSearchHit[] = []
  const errors: Partial<Record<SourceKey, string>> = {}
  settled.forEach((res, i) => {
    const { source } = tasks[i]
    if (res.status === 'fulfilled') {
      if (source === 'chat') chatItems.push(...(res.value as SearchResultPage).items)
      else if (source === 'fulltext') fulltextHits.push(...(res.value as MineruSearchHit[]))
      else semanticHits.push(...(res.value as MineruSearchHit[]))
    } else {
      const err = res.reason as ApiError
      if ((err as Error)?.name === 'AbortError') return
      errors[source] = friendlyMessage(err)
      console.warn('[HistorySearchPanel] search failed:', {
        kw,
        source,
        status: err.status,
        code: err.code,
        retryAfter: err.retryAfter,
      })
    }
  })
  sourceErrors.value = errors

  // 打分：chat 本地词频命中数 / doc 后端 document_score；
  // 三量纲不可比（dense ~[0,1] / BM25 无界 / 词频整数），各来源组内 min-max 归一化
  // **仅作跨来源合并排序标尺**；界面展示用 rawScore 真实分（归一会把组内首尾
  // 强制变成 1.00/0.00，见 types.ts::UnifiedItem）
  const chatRaw = chatItems.map((it) => countOccurrences(stripMarkTags(it.content_snippet), kw))
  const chatNorm = normalizeScores(chatRaw)
  const ftNorm = normalizeScores(fulltextHits.map((h) => h.document_score))
  const semNorm = normalizeScores(semanticHits.map((h) => h.document_score))

  const items: UnifiedItem[] = [
    ...chatItems.map(
      (it, i): UnifiedItem => ({ source: 'chat', score: chatNorm[i], rawScore: chatRaw[i], item: it }),
    ),
    ...fulltextHits.map(
      (h, i): UnifiedItem => ({
        source: 'fulltext',
        score: ftNorm[i],
        rawScore: h.document_score,
        doc: buildDocHit(h, kw),
      }),
    ),
    ...semanticHits.map(
      (h, i): UnifiedItem => ({
        source: 'semantic',
        score: semNorm[i],
        rawScore: h.document_score,
        doc: buildDocHit(h, kw),
      }),
    ),
  ]
  results.value = mergeAndSort(items)
  // 新结果集：展开态整体复位（key 含 index，重搜后同 key 指向不同条目）
  expandedKeys.clear()

  if (results.value.length) {
    searchState.value = 'success'
  } else if (Object.keys(errors).length) {
    // 全部勾选来源都失败且无任何结果 → 聚合错误摘要
    searchState.value = 'error'
    errorMessage.value = (Object.keys(errors) as SourceKey[])
      .map((s) => `${sourceLabel(s)}失败：${errors[s]}`)
      .join('；')
  } else {
    searchState.value = 'empty'
  }
}

function abortAndReset(): void {
  if (abortController) {
    abortController.abort()
    abortController = null
  }
  reqSeq++
  results.value = []
  expandedKeys.clear()
  searchState.value = 'idle'
  errorMessage.value = ''
  sourceErrors.value = {}
  activeIndex.value = -1
}

// v-for :key：同名文档可被全文+语义同时命中，source + id + 序号保证唯一
function resultKey(r: UnifiedItem, i: number): string {
  return r.source === 'chat'
    ? `chat-${r.item.message_id}-${i}`
    : `${r.source}-${r.doc.documentId}-${i}`
}

// ===== 文档下载（markdown 落盘；独立 AbortController，不与搜索共用）=====
async function downloadDoc(doc: DocHit): Promise<void> {
  if (downloadingIds.has(doc.documentId)) return // 防重入
  downloadingIds.add(doc.documentId)
  const dl = new AbortController()
  downloadControllers.add(dl)
  try {
    const md = await fetchDocumentMarkdown(doc.documentId, { signal: dl.signal })
    if (!md.markdown) {
      notify.warning('该文档无可下载内容', { category: 'chat', code: 'chat.history.doc_download_empty' })
      return
    }
    const blob = new Blob([md.markdown], { type: 'text/markdown;charset=utf-8' })
    saveBlobAs(blob, `${md.document_title}.md`)
    notify.success(`已下载「${md.document_title}.md」`, { category: 'chat', code: 'chat.history.doc_download_done' })
  } catch (e) {
    if ((e as Error)?.name === 'AbortError') return
    notify.error(`下载失败：${friendlyMessage(e as ApiError)}`, { category: 'chat', code: 'chat.history.doc_download_failed' })
    console.warn('[HistorySearchPanel] download failed:', {
      documentId: doc.documentId,
      status: (e as ApiError).status,
      code: (e as ApiError).code,
    })
  } finally {
    downloadControllers.delete(dl)
    downloadingIds.delete(doc.documentId)
  }
}

// ===== 输入框键盘导航 =====
function onInputKeydown(e: KeyboardEvent) {
  switch (e.key) {
    case 'ArrowDown':
      if (results.value.length) {
        e.preventDefault()
        activeIndex.value = (activeIndex.value + 1) % results.value.length
      }
      break
    case 'ArrowUp':
      if (results.value.length) {
        e.preventDefault()
        activeIndex.value =
          (activeIndex.value - 1 + results.value.length) % results.value.length
      }
      break
    case 'Enter': {
      // chat 条目跳转消息；doc 条目展开/收起（与行点击等效）
      const idx = activeIndex.value >= 0 ? activeIndex.value : 0
      const active = results.value[idx]
      if (!active) break
      e.preventDefault()
      if (active.source === 'chat') void jumpTo(active.item.message_id)
      else onResultClick(active, idx)
      break
    }
  }
}

// ===== 跳转（含上拉加载兜底） =====
async function jumpTo(messageId: number): Promise<void> {
  if (jumpState.value === 'jumping') return

  jumpState.value = 'jumping'
  try {
    // 先切回 chat 视图，让用户看到跳转目标
    ui.setView('chat')
    // 等待 ChatView 渲染（KeepAlive 切换是同步的，但 chat.ensureMessageLoaded 内部
    // 可能触发滚动，需要 DOM 已挂载）
    await nextTick()
    const ok = await chat.ensureMessageLoaded(messageId)
    if (!ok) {
      jumpState.value = 'failed'
      notify.warning('该消息不在可访问范围内（可能已被删除）', { category: 'chat', code: 'chat.history.jump_out_of_range' })
      scheduleJumpReset(3000)
      return
    }
    chat.highlightedMessageId = messageId
    jumpState.value = 'success'
    scheduleJumpReset(2000)
  } catch (e) {
    jumpState.value = 'failed'
    console.error('[HistorySearchPanel] jump failed:', e)
    notify.warning('跳转失败，请重试', { category: 'chat', code: 'chat.history.jump_failed' })
    scheduleJumpReset(3000)
  }
}

function scheduleJumpReset(delay: number): void {
  if (pendingJumpTimer) clearTimeout(pendingJumpTimer)
  pendingJumpTimer = setTimeout(() => {
    if (chat.highlightedMessageId !== null) chat.highlightedMessageId = null
    jumpState.value = 'idle'
    pendingJumpTimer = null
  }, delay)
}

// ===== 搜索历史交互 =====
function applyHistoryKeyword(kw: string): void {
  if (keyword.value === kw) {
    void doSearch(kw)
  } else {
    keyword.value = kw
  }
  inputRef.value?.focus()
}

async function confirmClear(): Promise<void> {
  const count = searchHistory.value.length
  if (!count) return
  try {
    await confirmBox(
      `确定清空全部 ${count} 条搜索记录吗？此操作不可撤销。`,
      '清空搜索记录',
      {
        type: 'warning',
        confirmButtonText: '清空',
        cancelButtonText: '取消',
        closeOnClickModal: true,
        closeOnPressEscape: true,
        customClass: 'ba-v3-search-clear-msgbox',
        modalClass: 'ba-v3-search-clear-modal',
      },
    )
    searchHistoryStore.clear()
    notify.success('已清空搜索记录', { category: 'chat', code: 'chat.history.clear_done' })
  } catch {
    // 用户取消：静默
  }
}

// ===== 生命周期 =====
// 视图激活时（首次 mount + KeepAlive 切回）自动 focus input
onMounted(() => {
  nextTick(() => inputRef.value?.focus())
})

onBeforeUnmount(() => {
  if (abortController) abortController.abort()
  if (debounceTimer) clearTimeout(debounceTimer)
  if (pendingJumpTimer) clearTimeout(pendingJumpTimer)
  downloadControllers.forEach((c) => c.abort())
  downloadControllers.clear()
})
</script>

<style scoped lang="scss">
// 搜索面板：撑满 .ba-v3-main flex 容器（不再是 absolute overlay）
.ba-v3-search-panel {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0; // 让 flex 子项可压缩，结果列表滚动正常
  overflow: hidden;
}

.ba-v3-search-input-row {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 16px; // 与 WorkspacePanel toolbar 的 padding 一致，让两个 ✕ 关闭按钮位置对齐
  border-bottom: 1px solid var(--ba-card-border);
  flex-shrink: 0;
}

// 左占位：与 .ba-v3-search-close 等宽，让中间 input-wrap 在视觉上左右对称
.ba-v3-search-input-spacer {
  width: 28px;
  flex-shrink: 0;
}

// 输入框容器：flex:1 撑满（窄屏自适应），最大 560px；margin:0 auto 让宽屏下视觉居中
.ba-v3-search-input-wrap-flex {
  position: relative;
  flex: 1;
  max-width: 560px;
  margin: 0 auto;
  display: flex;
  align-items: center;
}

// 关闭按钮：与 header toggle 同风格（透明 + hover 高亮），hover 色调红色暗示「关闭」
.ba-v3-search-close {
  flex-shrink: 0;
  width: 28px;
  height: 28px;
  padding: 0;
  background: transparent;
  border: none;
  border-radius: 6px;
  color: var(--ba-card-muted);
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: background 0.15s, color 0.15s;

  svg {
    width: 14px;
    height: 14px;
    fill: none;
    stroke: currentColor;
    stroke-width: 2;
    stroke-linecap: round;
    stroke-linejoin: round;
  }

  &:hover {
    background: var(--ba-danger-dim);
    color: var(--ba-accent-danger);
  }

  &:focus-visible {
    outline: 2px solid var(--ba-accent-brand, #3b82f6);
    outline-offset: 2px;
  }
}

.ba-v3-search-input-icon {
  position: absolute;
  left: 14px;
  top: 50%;
  transform: translateY(-50%);
  width: 16px;
  height: 16px;
  fill: none;
  stroke: var(--ba-card-muted);
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
  pointer-events: none;
}

.ba-v3-search-input {
  width: 100%;
  height: 38px;
  padding: 0 36px 0 38px;
  background: var(--ba-card-bg);
  border: 1px solid var(--ba-card-border);
  border-radius: 19px;
  color: var(--ba-card-text);
  font-size: 14px;
  outline: none;
  transition: border-color 0.15s, background 0.15s;

  &:focus {
    // focus 仅品牌色描边（无外发光光晕）
    border-color: var(--ba-accent-brand, #3b82f6);
    background: var(--ba-card-bg);
  }
  &::placeholder {
    color: var(--ba-card-muted);
  }
  &:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }
}

.ba-v3-search-clear {
  position: absolute;
  right: 8px;
  top: 50%;
  transform: translateY(-50%);
  width: 22px;
  height: 22px;
  padding: 0;
  background: transparent;
  border: none;
  color: var(--ba-card-muted);
  cursor: pointer;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  transition: background 0.15s, color 0.15s;

  svg {
    width: 12px;
    height: 12px;
    fill: none;
    stroke: currentColor;
    stroke-width: 2.5;
    stroke-linecap: round;
    stroke-linejoin: round;
  }

  &:hover {
    background: var(--ba-card-hover-bg);
    color: var(--ba-card-text);
  }
  &:focus-visible {
    outline: 2px solid var(--ba-accent-brand, #3b82f6);
    outline-offset: 1px;
  }
}

// ===== 来源复选框行 =====
.ba-v3-search-sources {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 8px 16px 10px;
  border-bottom: 1px solid var(--ba-card-border);
  flex-shrink: 0;
}

.ba-v3-search-source-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 10px;
  background: var(--ba-card-tag-bg);
  border: 1px solid var(--ba-card-border);
  border-radius: 12px;
  color: var(--ba-card-muted);
  cursor: pointer;
  font-size: 12px;
  font-family: inherit;
  user-select: none;
  transition: border-color 0.12s, color 0.12s, background 0.12s;

  // 原生 checkbox 藏掉视觉（保留无障碍语义），勾选态由 pill 整体表达
  input {
    position: absolute;
    opacity: 0;
    width: 0;
    height: 0;
    margin: 0;
  }

  // 选中/未选中差异走「形状（空心→实心点）+ 颜色（muted→品牌色）」双通道，
  // 底色差异弱（同为品牌色低透明度）不可单靠。聊天区隔离：从 accent.brand
  // 派生，不消费 --ba-button-*（按钮组配置不影响聊天界面）
  &.checked {
    color: var(--ba-accent-brand, #3b82f6);
    border-color: var(--ba-accent-brand, #3b82f6);
    background: color-mix(in srgb, var(--ba-accent-brand, #3b82f6) 10%, transparent);

    .ba-v3-search-source-dot {
      background: var(--ba-accent-brand, #3b82f6);
      border-color: var(--ba-accent-brand, #3b82f6);
      box-shadow: 0 0 0 2px var(--ba-brand-glow);
    }
  }

  &:hover {
    border-color: var(--ba-accent-brand, #3b82f6);
  }
  // 仅键盘聚焦显外框（无障碍焦点指示）；鼠标点击 checkbox 获得的非 visible
  // 焦点不触发外框。:has 支持面（Chrome 105+）高于本文件已用的 color-mix（111+）
  &:has(input:focus-visible) {
    outline: 2px solid var(--ba-accent-brand, #3b82f6);
    outline-offset: 1px;
  }
}

.ba-v3-search-source-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  border: 1.5px solid var(--ba-card-muted); // 未选中：空心灰点
  background: transparent;
  flex-shrink: 0;
  transition: background 0.12s, border-color 0.12s, box-shadow 0.12s;
}

// 部分来源失败警告条（成功来源结果照常展示）
.ba-v3-search-source-errors {
  margin: 8px 14px 0;
  padding: 6px 10px;
  border: 1px solid var(--ba-accent-danger);
  border-radius: 6px;
  background: var(--ba-danger-dim);
}

.ba-v3-search-source-error {
  font-size: 12px;
  color: var(--ba-accent-danger);
  line-height: 1.6;

  & + & {
    margin-top: 2px;
  }
}

.ba-v3-search-results {
  flex: 1;
  overflow-y: auto;
  padding: 4px 0;

  &::-webkit-scrollbar {
    width: 6px;
  }
  &::-webkit-scrollbar-thumb {
    background: var(--ba-scrollbar-thumb);
    border-radius: 3px;
  }
  &::-webkit-scrollbar-thumb:hover {
    background: var(--ba-scrollbar-thumb-hover);
  }
}

.ba-v3-search-idle {
  flex: 1;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.ba-v3-search-history-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 18px 8px;
  flex-shrink: 0;
}

.ba-v3-search-history-title {
  font-size: 12px;
  font-weight: 500;
  color: var(--ba-card-muted);
  letter-spacing: 0.3px;
}

.ba-v3-search-history-clear-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 8px;
  background: transparent;
  border: none;
  border-radius: 6px;
  color: var(--ba-card-muted);
  cursor: pointer;
  font-size: 12px;
  font-family: inherit;
  transition: background 0.12s, color 0.12s;

  svg {
    width: 12px;
    height: 12px;
    fill: none;
    stroke: currentColor;
    stroke-width: 2;
    stroke-linecap: round;
    stroke-linejoin: round;
  }

  &:hover {
    background: var(--ba-danger-dim);
    color: var(--ba-accent-danger);
  }
  &:focus-visible {
    outline: 2px solid var(--ba-accent-brand, #3b82f6);
    outline-offset: 2px;
  }
}

.ba-v3-search-history-list {
  flex: 1;
  overflow-y: auto;
  padding: 4px 14px 14px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-content: flex-start;

  &::-webkit-scrollbar {
    width: 6px;
  }
  &::-webkit-scrollbar-thumb {
    background: var(--ba-scrollbar-thumb);
    border-radius: 3px;
  }
}

.ba-v3-search-history-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 100%;
  padding: 5px 10px;
  background: var(--ba-card-tag-bg);
  border: 1px solid var(--ba-card-border);
  border-radius: 14px;
  color: var(--ba-card-text);
  cursor: pointer;
  font-size: 12px;
  font-family: inherit;
  transition: background 0.12s, border-color 0.12s, color 0.12s;

  svg {
    width: 11px;
    height: 11px;
    fill: none;
    stroke: var(--ba-card-muted);
    stroke-width: 2;
    stroke-linecap: round;
    stroke-linejoin: round;
    flex-shrink: 0;
  }

  &:hover {
    background: var(--ba-card-tag-bg);
    border-color: var(--ba-accent-brand, #3b82f6);

    svg {
      stroke: currentColor;
    }
  }
  &:focus-visible {
    outline: 2px solid var(--ba-accent-brand, #3b82f6);
    outline-offset: 2px;
  }
}

.ba-v3-search-history-chip-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 200px;
}

.ba-v3-search-hint {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 40px 20px;
  color: var(--ba-card-muted);
  font-size: 13px;
  text-align: center;
  user-select: none;

  svg {
    width: 36px;
    height: 36px;
    fill: none;
    stroke: currentColor;
    stroke-width: 1.5;
    stroke-linecap: round;
    stroke-linejoin: round;
    opacity: 0.5;
  }
}

.ba-v3-search-status {
  padding: 18px 12px;
  font-size: 13px;
  color: var(--ba-card-muted);
  text-align: center;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
}
.ba-v3-search-status-error {
  color: var(--ba-accent-danger);
}

.ba-v3-spinner-sm {
  width: 12px;
  height: 12px;
  border: 2px solid var(--ba-card-border);
  border-top-color: var(--ba-card-muted);
  border-radius: 50%;
  animation: ba-v3-spin 0.8s linear infinite;
  display: inline-block;
}
@keyframes ba-v3-spin {
  to {
    transform: rotate(360deg);
  }
}

.ba-v3-search-result {
  display: flex;
  align-items: stretch;
  padding: 10px 18px;
  cursor: pointer;
  border-bottom: 1px solid var(--ba-card-border);
  transition: background 0.12s, color 0.12s;

  &:last-child {
    border-bottom: none;
  }
  &:hover,
  &.active {
    // 聊天界面隔离：不消费按钮组 token，用 accent 派生半透明底
    background: color-mix(in srgb, var(--ba-accent-brand, #3b82f6) 10%, transparent);
  }
}

.ba-v3-search-result-main {
  flex: 1;
  min-width: 0;
}

.ba-v3-search-result-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 4px;
}

.ba-v3-search-result-role {
  font-size: 10px;
  padding: 1px 6px;
  border-radius: 3px;
  font-weight: 500;
  &.role-user {
    background: var(--ba-card-tag-bg);
    color: var(--ba-accent-brand);
  }
  &.role-assistant {
    background: var(--ba-status-success-dim);
    color: var(--ba-status-success);
  }
}

// 来源徽章：聊天记录 / 全文（brand 系）/ 语义（success 系），风格同 role 徽章
.ba-v3-search-result-source {
  font-size: 10px;
  padding: 1px 6px;
  border-radius: 3px;
  font-weight: 500;
  flex-shrink: 0;

  &.src-chat {
    background: var(--ba-card-hover-bg);
    color: var(--ba-card-muted);
  }
  &.src-fulltext {
    background: var(--ba-card-tag-bg);
    color: var(--ba-accent-brand);
  }
  &.src-semantic {
    background: var(--ba-status-success-dim);
    color: var(--ba-status-success);
  }
}

// 真实分数展示（chat=命中次数文案，doc=原始分；title 悬浮说明量纲），归一分仅排序用
.ba-v3-search-result-score {
  font-size: 10px;
  padding: 1px 5px;
  border-radius: 3px;
  color: var(--ba-card-muted);
  background: var(--ba-card-hover-bg);
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
  cursor: default;
}

// 文档条目：两行标注式（文档名 / 检索内容），标注前缀统一灰字
.ba-v3-search-result-label {
  color: var(--ba-card-muted);
  font-weight: 400;
  flex-shrink: 0;
}

.ba-v3-search-result-docname {
  display: flex;
  align-items: baseline;
  min-width: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--ba-card-text);
  margin-bottom: 2px;
}

.ba-v3-search-result-docname-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap; // 超长文件名单行省略，完整名走外层 :title 悬浮
}

.ba-v3-search-result-content {
  display: flex;
  align-items: baseline;
  min-width: 0;
  font-size: 12px;
  color: var(--ba-card-text);
  line-height: 1.5;

  &.is-empty {
    color: var(--ba-card-muted);
  }
}

.ba-v3-search-result-content-text {
  min-width: 0;
  word-break: break-word;
  // 收起态 2 行钳制（与 chat 摘要同款），展开态放开
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;

  &.expanded {
    display: block;
    -webkit-line-clamp: none;
    overflow: visible;
  }
}

// 展开/收起指示（doc 条目 meta 行末尾，展开时旋转 180°）
.ba-v3-search-expand-hint {
  margin-left: auto;
  display: inline-flex;
  color: var(--ba-card-muted);
  transition: transform 0.15s ease, color 0.15s;
  flex-shrink: 0;

  svg {
    width: 12px;
    height: 12px;
    fill: none;
    stroke: currentColor;
    stroke-width: 2;
    stroke-linecap: round;
    stroke-linejoin: round;
  }

  &.open {
    transform: rotate(180deg);
  }
}

.ba-v3-search-result-time {
  font-size: 11px;
  color: var(--ba-card-muted);
}

.ba-v3-search-result-snippet,
.ba-v3-search-result-content-text {
  :deep(mark) {
    background: var(--ba-brand-dim);
    color: inherit;
    padding: 0 2px;
    border-radius: 2px;
    font-weight: 500;
  }
}

.ba-v3-search-result-snippet {
  font-size: 13px;
  color: var(--ba-card-text);
  line-height: 1.5;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  word-break: break-word;
}

.ba-v3-search-jump-btn {
  flex-shrink: 0;
  align-self: center;
  width: auto;
  padding: 5px 10px;
  background: transparent;
  border: none;
  color: var(--ba-card-muted);
  cursor: pointer;
  border-radius: 6px;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-family: inherit;
  transition: background 0.12s, color 0.12s;

  &:hover {
    background: var(--ba-card-tag-bg);
    color: var(--ba-card-text);
  }
  &:focus-visible {
    outline: 2px solid var(--ba-accent-brand, #3b82f6);
    outline-offset: 2px;
  }
  // 下载中：按钮禁用 + spinner
  &:disabled {
    cursor: wait;
    opacity: 0.7;
  }
}

.ba-v3-search-jump-label {
  font-size: 12px;
  line-height: 1;
  color: inherit;
  flex-shrink: 0;
  white-space: nowrap;
}

.ba-v3-icon {
  width: 16px;
  height: 16px;
  fill: none;
  stroke: currentColor;
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
  flex-shrink: 0;
  display: block;
}

@media (prefers-reduced-motion: reduce) {
  .ba-v3-search-input,
  .ba-v3-search-result,
  .ba-v3-search-jump-btn,
  .ba-v3-search-clear,
  .ba-v3-search-history-chip,
  .ba-v3-search-history-clear-btn,
  .ba-v3-search-source-pill,
  .ba-v3-search-expand-hint {
    transition: none !important;
  }
  .ba-v3-spinner-sm {
    animation-duration: 1.5s;
  }
}
</style>

<style lang="scss">
/* 全局样式（非 scoped）：ElMessageBox 通过 Teleport 挂到 body 末尾，
   scoped 不能命中；必须用独立的非 scoped style 块。
   命名空间 ba-v3-search-clear-* 隔离，避免污染其他 element-plus 弹窗。 */

.ba-v3-search-clear-modal {
  z-index: 100000 !important;
  align-items: center !important;
}

.ba-v3-search-clear-msgbox {
  z-index: 100001 !important;
  margin-top: 0 !important;
}

.ba-v3-search-clear-modal.fade-in-linear-leave-from,
.ba-v3-search-clear-modal.fade-in-linear-leave-active,
.ba-v3-search-clear-modal.fade-in-linear-leave-to {
  pointer-events: none !important;
}
</style>
