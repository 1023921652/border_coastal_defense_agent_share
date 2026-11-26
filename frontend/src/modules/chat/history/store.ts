import { defineStore } from 'pinia'
import { ref, watch } from 'vue'
import { getAuthContext } from '@/core/auth-context'

// 历史记录容量上限：超出截断老的（用户已确认 10 条）
const MAX_HISTORY = 10
// 按 threadId 隔离（现 = supervisor-consult 值班员对话身份）：与 chat store 的 v3_chat_<scope> 模式一致
const KEY_PREFIX = 'v3_search_history_'

export interface SearchHistoryEntry {
  keyword: string
  ts: number // unix ms，最近一次搜索时间
}

/**
 * 搜索关键字历史记录 store。
 *
 * 持久化策略：
 * - localStorage key = `v3_search_history_<auth.threadId>`（supervisor-consult 值班员对话身份）
 * - 未登录（threadId 为空）→ 仅内存态，不持久化（功能降级）
 * - watch threadId immediate → store 实例化即加载；切换/重登自动 reload
 *
 * 异常处理：
 * - JSON.parse 失败 / localStorage 满 / 隐私模式 → 全部 try/catch，不抛错给上层
 * - 数据 schema 校验：filter 掉非法条目（旧版损坏 / 手改 localStorage）
 */
export const useSearchHistoryStore = defineStore('searchHistory', () => {
  const history = ref<SearchHistoryEntry[]>([])

  // namespace key：threadId 为空时返 null，调用方跳过持久化
  function scopedKey(): string | null {
    const tid = getAuthContext().getThreadId()
    return tid ? `${KEY_PREFIX}${tid}` : null
  }

  /**
   * 加载：登录后 / user 切换 / 组件 mount 时调用；幂等。
   * JSON 损坏或 schema 不匹配时 fallback []，不抛。
   */
  function load(): void {
    const key = scopedKey()
    if (!key) {
      // 未登录（fallback 模式）：内存清空，避免上个别用户的记录残留
      history.value = []
      return
    }
    const raw = localStorage.getItem(key)
    if (!raw) {
      history.value = []
      return
    }
    try {
      const parsed = JSON.parse(raw)
      if (Array.isArray(parsed)) {
        history.value = parsed
          .filter(
            (e): e is SearchHistoryEntry =>
              typeof e === 'object' &&
              e !== null &&
              typeof (e as SearchHistoryEntry).keyword === 'string' &&
              typeof (e as SearchHistoryEntry).ts === 'number',
          )
          .slice(0, MAX_HISTORY)
      } else {
        history.value = []
      }
    } catch {
      console.warn('[searchHistory] load failed, fallback to empty')
      history.value = []
    }
  }

  function persist(): void {
    const key = scopedKey()
    if (!key) return // 未登录不持久化
    try {
      localStorage.setItem(key, JSON.stringify(history.value))
    } catch (e) {
      // QuotaExceededError / Safari 隐私模式：catch + warn，不阻塞 add 的内存更新
      console.warn('[searchHistory] persist failed:', e)
    }
  }

  /**
   * 新增搜索记录：
   * 1. trim 后空字符串不入库（防误触）
   * 2. 同关键字先 filter 删除，再 unshift 到顶部 → 实现「去重置顶」
   * 3. 超 MAX_HISTORY 截断老的
   */
  function add(keyword: string): void {
    const kw = keyword.trim()
    if (!kw) return
    const filtered = history.value.filter((e) => e.keyword !== kw)
    filtered.unshift({ keyword: kw, ts: Date.now() })
    history.value = filtered.slice(0, MAX_HISTORY)
    persist()
  }

  function clear(): void {
    history.value = []
    const key = scopedKey()
    if (key) {
      try {
        localStorage.removeItem(key)
      } catch (e) {
        console.warn('[searchHistory] clear localStorage failed:', e)
      }
    }
  }

  // watch user 切换：自动 reload
  // immediate: true → store 首次实例化时也加载一次（无需外部调 init）
  watch(
    () => getAuthContext().getThreadId(),
    () => load(),
    { immediate: true },
  )

  return { history, load, add, clear }
})
