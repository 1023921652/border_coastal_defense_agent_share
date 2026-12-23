// 对话 store：消息列表 / 发送 / 流式追加 / 中断 / 后端历史 + 资产上传
// 协议走 OpenAI 兼容 /v1/chat/completions；thread_id 由 client 显式注入 X-Thread-Id header
//
// 双数据源：
//   1) 后端 MySQL（chat_messages + chat_assets）：主路径，多端一致
//   2) localStorage 兜底（旧持久化 / 离线 dev 测试）：fallback
//
// sendStream 改造（v3.2 Phase 5）：
//   - optimistic UI：先 push pending user 消息（status='uploading' → 'synced'）
//   - 图片上传：base64 → 后端 asset；URL 改 asset://<id> 协议
//   - 失败保留可重发：status='failed' + error，UI 显示重发按钮
import { defineStore } from 'pinia'
import { watch } from 'vue'
import type {
  AssetUploadResponse,
  ChatMessage,
  MessageItemDTO,
  OpenAIChatRequest,
  OpenAIStreamChunk,
  ToolStatus,
} from '@/modules/chat/types'
import { chat as apiChat, streamChat as apiStreamChat } from '@/modules/chat/api/chat'
import * as chatHistoryApi from '@/modules/chat/api/history'
import { useSettingsStore } from '@/core/stores/settings'
import { useUiStore } from '@/core/stores/ui'
import { randomUuid } from '@/core/utils/uuid'
import { ApiError } from '@/core/errors/apiError'
import { getAuthContext } from '@/core/auth-context'
import { useVoiceSession } from '@/modules/chat/voice/useVoiceSession'
import type { VoiceEvent, VoiceStatus } from '@/modules/chat/voice/useVoiceSession'
import {
  saveImage,
  loadImage,
  deleteImages,
  deleteByPrefix,
  migrateImagePrefix,
  base64ToBlob,
  blobToBase64,
  cacheGet,
  cachePut,
} from '@/modules/chat/imageStore'
import { saveBlobAs } from '@/core/utils/download'
import {
  messageKeyOf,
  blobToDataUrl,
  buildChatMarkdown,
  exportMdFileName,
} from '@/modules/chat/utils/exportMarkdown'

interface ChatState {
  messages: ChatMessage[]
  isProcessing: boolean
  abortController: AbortController | null
  lastError: string | null
  /** 当前流式正在追加的 assistant 消息索引（-1 表示无） */
  streamingIndex: number
  // ============ Phase 3/5 cursor 分页 + 加载状态 ============
  cursor: string | null
  hasMore: boolean
  isLoadingOlder: boolean
  isLoadingInitial: boolean
  sessionInitialized: boolean
  activeThreadId: string | null
  /** 历史搜索跳转触发器：HistorySearch 写入 → MessageList watch 滚动+闪烁，2s 后清空 */
  highlightedMessageId: number | string | null
  // ============ 实时语音会话（useVoiceSession composable 驱动） ============
  /** 语音会话状态（idle=未开启） */
  voiceStatus: VoiceStatus
  /** ASR 实时字幕（InputBar 顶部字幕条消费） */
  voicePartialText: string
  // ============ 多选导出 / 删除（气泡勾选 → 底部操作栏） ============
  /** 多选模式（气泡显示勾选框、点击切换选中） */
  selectionMode: boolean
  /** 已选中消息 key 列表（messageKeyOf 生成） */
  selectedKeys: string[]
  /** 导出进行中（图片下载期间防重入） */
  isExporting: boolean
  /** 删除进行中（后端删除期间防重入） */
  isDeleting: boolean
}

const DEFAULT_MODEL = 'deepseek-chat'
const SAVE_DEBOUNCE_MS = 800
const DAY_MS = 86_400_000
// tool 历史上限：超过则截断老的，防长对话内存膨胀 + localStorage 超额
const MAX_TOOL_HISTORY = 20
// 单条消息分页大小（首屏 + 上拉）
const PAGE_SIZE = 30

// 模块级 debounce 计时器
let saveTimer: ReturnType<typeof setTimeout> | null = null

// 语音会话 composable 实例（store 外持有：内部 refs 不需要 Pinia 持久化）
let voiceSession: ReturnType<typeof useVoiceSession> | null = null
// 语音 turn 正在流式追加的 assistant 消息索引（-1 表示无）
let voiceStreamingIdx = -1

/**
 * 按 run_id 合并 tool status 到 history 数组。
 * - run_id 非空：按 run_id 索引（同一次 tool 调用的 start/end/error 共享 run_id）
 * - run_id 为空：按 name 退化（同 name 覆盖，串行场景 OK）
 * 上限 MAX_TOOL_HISTORY，超出截断老的（保留最近 N 条）。
 */
function mergeToolStatus(hist: ToolStatus[] | undefined, s: ToolStatus): ToolStatus[] {
  const arr = hist ? [...hist] : []
  const targetKey = s.run_id || s.name
  const keyOf = (x: ToolStatus) => (s.run_id ? x.run_id : x.name)
  const i = arr.findIndex((x) => keyOf(x) === targetKey)
  if (i >= 0) {
    arr[i] = s
  } else {
    arr.push(s)
  }
  return arr.length > MAX_TOOL_HISTORY ? arr.slice(arr.length - MAX_TOOL_HISTORY) : arr
}

/**
 * 把 streaming 消息中所有 start 态 tool 标记为最终态。
 * - state='end' + detail='已取消'：用户主动 abort（视觉绿 ✓，符合预期「我自己取消的」）
 * - state='error' + detail='中断'：agent crash / 网络断 / 未预期异常（红 ✗ 提示异常）
 */
function finalizeInterruptedToolStatus(
  hist: ToolStatus[] | undefined,
  state: 'end' | 'error',
  detail: string,
): ToolStatus[] | undefined {
  if (!hist || !hist.some((s) => s.state === 'start')) return hist
  return hist.map((s) => (s.state === 'start' ? { ...s, state, detail } : s))
}

// 持久化镜像里的消息类型（localStorage 落盘格式：剥除 images，加 imageIds 引用）
interface PersistedMessage {
  role: 'user' | 'assistant' | 'system'
  content: string
  ts?: number
  imageIds?: string[]
  toolHistory?: ToolStatus[]  // 按 run_id 索引；持久化时过滤 start 态（脏数据）
}

/** 当前会话 scope（auth-context 提供，= user_id）；空表未登录，调用方需提前 return */
function currentScope(): string {
  return getAuthContext().getThreadId()
}

/** 友好错误信息（同 auth/utils 行为） */
function friendlyMessage(err: unknown): string {
  if (err instanceof ApiError) return err.message
  if (err instanceof Error) return err.message
  return String(err)
}

/** 前端本地生成的临时消息 id（多选 key / 渲染 key 稳定；后端加载时整体替换） */
function genLocalMsgId(): string {
  return `local-${randomUuid()}`
}

/** 把后端 MessageItemDTO 转成前端 ChatMessage（含图片懒加载 URL 占位） */
function fromBackendMessage(m: MessageItemDTO): ChatMessage {
  return {
    id: m.id,
    message_uuid: m.message_uuid,
    role: m.role,
    content: m.content_text,
    ts: new Date(m.created_at).getTime(),
    image_asset_ids: m.image_asset_ids ?? [],
    images: m.image_asset_ids?.length
      ? m.image_asset_ids.map((id: string) => `asset://${id}`)
      : undefined,
    status: 'synced',
  }
}

export const useChatStore = defineStore('chat', {
  state: (): ChatState => ({
    messages: [],
    isProcessing: false,
    abortController: null,
    lastError: null,
    streamingIndex: -1,
    cursor: null,
    hasMore: false,
    isLoadingOlder: false,
    isLoadingInitial: false,
    sessionInitialized: false,
    activeThreadId: null,
    highlightedMessageId: null,
    voiceStatus: 'idle',
    voicePartialText: '',
    selectionMode: false,
    selectedKeys: [],
    isExporting: false,
    isDeleting: false,
  }),
  getters: {
    canSend: (s) => !s.isProcessing,
    /** 语音会话进行中（含 connecting；error/idle 不算） */
    isVoiceActive: (s) => s.voiceStatus !== 'idle' && s.voiceStatus !== 'error',
    lastUserMessage: (s) => {
      for (let i = s.messages.length - 1; i >= 0; i--) {
        if (s.messages[i].role === 'user') return s.messages[i]
      }
      return null
    },
  },
  actions: {
    /** 推入用户消息；返回 history（不含该消息） */
    pushUserMessage(content: string, images?: string[]): ChatMessage[] {
      const history = [...this.messages]
      const userMsg: ChatMessage = {
        id: genLocalMsgId(),
        role: 'user',
        content,
        images,
        ts: Date.now(),
      }
      this.messages.push(userMsg)
      return history
    },

    /** 把 user 文本 + images 组装成 OpenAI 兼容请求体（仅发最新一条） */
    buildRequest(content: string, images: string[], stream: boolean): OpenAIChatRequest {
      // images 元素可能是 data URL / blob URL / asset://<id>
      // 发到后端时 asset:// 协议透传，data URL 兼容（vision 模型）
      const userContent = images.length
        ? [
            { type: 'text' as const, text: content },
            ...images.map((url) => ({
              type: 'image_url' as const,
              image_url: { url },
            })),
          ]
        : content
      return {
        model: DEFAULT_MODEL,
        messages: [{ role: 'user', content: userContent }],
        stream,
      }
    },

    /**
     * 流式发送（Phase 5 改造）：
     * 1. optimistic push user msg（status='uploading'）
     * 2. 并发上传图片到后端 → 替换 URL 为 asset://<id>
     * 3. 发 SSE 流式请求；失败标 status='failed' + 重发按钮
     */
    async sendStream(content: string, images: string[] = []) {
      if (this.isProcessing) return
      // 打字与语音互斥：语音会话进行中不接受键盘发送
      if (this.isVoiceActive) return
      const scope = currentScope()
      if (!scope) {
        this.lastError = '会话未初始化，请重新登录'
        this.messages.push({
          id: genLocalMsgId(),
          role: 'assistant',
          content: '[回答失败] 会话未初始化',
          ts: Date.now(),
        })
        return
      }
      this.isProcessing = true
      this.lastError = null
      this.abortController = new AbortController()

      // 1. optimistic push user msg
      const tempId = `local-${Date.now()}`
      const userMsg: ChatMessage = {
        id: tempId,
        role: 'user',
        content,
        images: images.length ? [...images] : undefined,
        ts: Date.now(),
        status: images.length ? 'uploading' : 'synced',
      }
      this.messages.push(userMsg)
      const assistantIdx = this.messages.length
      this.messages.push({ id: genLocalMsgId(), role: 'assistant', content: '', ts: Date.now(), status: 'streaming' })
      this.streamingIndex = assistantIdx

      // 2. 上传图片（如有）；失败标 failed，保留消息可重发
      // 已是 asset:// 协议（retrySend 重发已上传成功的消息）→ 跳过上传直接发
      const isAlreadyAsset = images.length > 0 && images.every((u) => u.startsWith('asset://'))
      let sentImages = images
      if (images.length && !isAlreadyAsset) {
        try {
          const uploaded = await this._uploadImages(scope, images)
          // swap 本地 URL → asset://<id>
          userMsg.images = uploaded.map((r) => r.thumb_small_url || `asset://${r.asset_id}`)
          userMsg.image_asset_ids = uploaded.map((r) => r.asset_id)
          userMsg.status = 'synced'
          sentImages = uploaded.map((r) => `asset://${r.asset_id}`)
        } catch (e) {
          userMsg.status = 'failed'
          userMsg.error = `图片上传失败：${friendlyMessage(e)}`
          this.isProcessing = false
          this.abortController = null
          this.streamingIndex = -1
          // 移除占位 assistant 消息
          this.messages.pop()
          return
        }
      } else if (isAlreadyAsset) {
        // retrySend 重发已上传成功的消息：解出 asset_id 并标 synced
        userMsg.image_asset_ids = images.map((u) => u.replace(/^asset:\/\//, ''))
        userMsg.status = 'synced'
      }

      try {
        await apiStreamChat(
          this.buildRequest(content, sentImages, true),
          (chunk: OpenAIStreamChunk) => this.onStreamChunk(assistantIdx, chunk),
          this.abortController.signal,
        )
        // 流式成功：assistant 标 synced
        const am = this.messages[assistantIdx]
        if (am) am.status = 'synced'
      } catch (e: unknown) {
        // 区分用户主动 abort vs 系统异常：abort 不报错（用户自己取消的），系统异常标 [回答失败]
        const isAbort =
          (e instanceof DOMException && e.name === 'AbortError') ||
          this.abortController?.signal.aborted === true
        // 中断兜底：所有未完成 start 转 end（abort）或 error（系统异常）
        const m = this.messages[assistantIdx]
        if (m) {
          m.toolHistory = finalizeInterruptedToolStatus(
            m.toolHistory,
            isAbort ? 'end' : 'error',
            isAbort ? '已取消' : '中断',
          )
          // 未归档的思考缓冲收进折叠区（中断时保留已生成的思考过程）
          if (m.thinking) {
            m.thinkingHistory = [...(m.thinkingHistory ?? []), m.thinking]
            m.thinking = ''
          }
          m.thinkingDone = true
          if (m.thinkingStartTs) {
            m.thinkingElapsedMs = Date.now() - m.thinkingStartTs
          }
        }
        if (isAbort) {
          // 首字节未到用户主动中断：占位 content 与 toolHistory 均空 →
          // 移除占位避免残留空气泡；已有内容（含已归档思考）则保留并标 synced
          const isEmpty =
            !!m &&
            !m.content &&
            !(m.toolHistory && m.toolHistory.length) &&
            !(m.thinkingHistory && m.thinkingHistory.length)
          if (isEmpty) {
            this.messages.splice(assistantIdx, 1)
          } else if (m) {
            m.status = 'synced'
          }
        } else {
          this.lastError = friendlyMessage(e)
          if (m) {
            m.content = `[回答失败] ${this.lastError}`
            m.status = 'failed'
            m.error = this.lastError
          }
        }
      } finally {
        this.isProcessing = false
        this.abortController = null
        this.streamingIndex = -1
        // 流式结束：不再走 localStorage 落盘（后端 _deferred_persist 已落库）
        // 保留兜底：仅当后端不可达时降级 localStorage（dev 测试）
        if (!this.sessionInitialized) {
          this.flushSave(scope)
        }
      }
    },

    /** 非流式发送（调试用） */
    async sendSync(content: string, images: string[] = []) {
      if (this.isProcessing) return
      const scope = currentScope()
      if (!scope) {
        this.lastError = '会话未初始化，请重新登录'
        this.messages.push({
          id: genLocalMsgId(),
          role: 'assistant',
          content: '[回答失败] 会话未初始化',
          ts: Date.now(),
        })
        return
      }
      this.isProcessing = true
      this.lastError = null

      // 1. optimistic push user msg
      const tempId = `local-${Date.now()}`
      const userMsg: ChatMessage = {
        id: tempId,
        role: 'user',
        content,
        images: images.length ? [...images] : undefined,
        ts: Date.now(),
        status: images.length ? 'uploading' : 'synced',
      }
      this.messages.push(userMsg)

      // 2. 上传图片（如有）；失败标 failed，保留消息可重发
      // 已是 asset:// 协议（retrySend 重发）→ 跳过上传
      const isAlreadyAsset = images.length > 0 && images.every((u) => u.startsWith('asset://'))
      let sentImages = images
      if (images.length && !isAlreadyAsset) {
        try {
          const uploaded = await this._uploadImages(scope, images)
          userMsg.images = uploaded.map((r) => r.thumb_small_url || `asset://${r.asset_id}`)
          userMsg.image_asset_ids = uploaded.map((r) => r.asset_id)
          userMsg.status = 'synced'
          sentImages = uploaded.map((r) => `asset://${r.asset_id}`)
        } catch (e) {
          userMsg.status = 'failed'
          userMsg.error = `图片上传失败：${friendlyMessage(e)}`
          this.isProcessing = false
          return
        }
      } else if (isAlreadyAsset) {
        userMsg.image_asset_ids = images.map((u) => u.replace(/^asset:\/\//, ''))
        userMsg.status = 'synced'
      }

      try {
        const resp = await apiChat(this.buildRequest(content, sentImages, false))
        this.messages.push({
          id: genLocalMsgId(),
          role: 'assistant',
          content: resp.choices[0]?.message?.content ?? '',
          ts: Date.now(),
        })
      } catch (e: unknown) {
        this.lastError = friendlyMessage(e)
        this.messages.push({
          id: genLocalMsgId(),
          role: 'assistant',
          content: `[回答失败] ${this.lastError}`,
          ts: Date.now(),
        })
      } finally {
        this.isProcessing = false
        if (!this.sessionInitialized) this.flushSave(scope)
      }
    },

    abort() {
      this.abortController?.abort()
    },

    // ============ 实时语音会话 ============

    /** 开启语音会话（InputBar 语音按钮触发）；打字进行中拒绝 */
    async startVoiceSession() {
      if (this.isVoiceActive || this.isProcessing) return
      this.voiceStatus = 'connecting'
      const session = useVoiceSession({
        onEvent: (e) => this._onVoiceEvent(e),
        onNotice: (message) => {
          this.lastError = message
        },
      })
      voiceSession = session
      // composable 状态同步进 store（InputBar 只读 store）
      watch(session.status, (v) => {
        this.voiceStatus = v
      })
      watch(session.partialText, (v) => {
        this.voicePartialText = v
      })
      try {
        await session.start()
      } catch (e) {
        // 麦克风拒绝 / 未登录等：composable 内已置 error 态
        this.lastError = e instanceof Error ? e.message : String(e)
        throw e
      }
    },

    /** 结束语音会话（按钮二态 / 登出联动）；幂等 */
    stopVoiceSession() {
      voiceSession?.stop()
      voiceSession = null
      voiceStreamingIdx = -1
      this.voiceStatus = 'idle'
      this.voicePartialText = ''
    },

    /** 手动打断当前播报/思考（语音字幕条按钮）；状态等服务端确认 */
    interruptVoicePlayback() {
      voiceSession?.interrupt()
    },

    /** 语音 turn 事件分派（composable onEvent → 这里） */
    _onVoiceEvent(e: VoiceEvent) {
      switch (e.type) {
        case 'asr-final':
          this._beginVoiceTurn(e.text)
          break
        case 'agent-chunk': {
          if (voiceStreamingIdx < 0) break
          // 复用打字链路的 chunk 处理（tool_status / content / [stream error] 全兼容）
          this.onStreamChunk(voiceStreamingIdx, {
            choices: [{ delta: e.delta }],
          } as OpenAIStreamChunk)
          break
        }
        case 'agent-done':
          this._endVoiceTurn(true)
          break
        case 'interrupted':
          // barge-in：保留已流出的内容，按「用户主动结束」收尾
          this._endVoiceTurn('interrupted')
          break
        case 'error':
          if (e.code === 'agent_error' || e.code === 'internal') {
            this._endVoiceTurn(false)
          }
          break
        case 'closed':
          // WS 断开（非主动 stop）：turn 若在流式，标失败收尾
          this._endVoiceTurn(false)
          break
      }
    },

    /** 语音 turn 起点：复刻 sendStream 的 optimistic push（无图片路径） */
    _beginVoiceTurn(text: string) {
      if (this.isProcessing) return
      this.isProcessing = true
      this.lastError = null
      this.messages.push({
        id: genLocalMsgId(),
        role: 'user',
        content: text,
        ts: Date.now(),
        status: 'synced',
      })
      this.messages.push({ id: genLocalMsgId(), role: 'assistant', content: '', ts: Date.now(), status: 'streaming' })
      voiceStreamingIdx = this.messages.length - 1
      this.streamingIndex = voiceStreamingIdx
    },

    /**
     * 语音 turn 收尾。
     * - true：正常完成 → synced
     * - 'interrupted'：barge-in，保留内容 → synced（未完成 tool 状态置「已取消」）
     * - false：失败 → '[回答失败]' + failed
     * 持久化由后端 stream_chat 的 _deferred_persist 负责（本地不 flushSave）
     */
    _endVoiceTurn(ok: boolean | 'interrupted') {
      if (voiceStreamingIdx < 0) {
        this.isProcessing = false
        this.streamingIndex = -1
        return
      }
      const m = this.messages[voiceStreamingIdx]
      voiceStreamingIdx = -1
      this.isProcessing = false
      this.streamingIndex = -1
      if (!m) return
      if (ok === true || ok === 'interrupted') {
        if (ok === 'interrupted') {
          m.toolHistory = finalizeInterruptedToolStatus(m.toolHistory, 'end', '已取消')
        }
        // 首句未到即被打断/结束：移除空气泡避免残留
        if (!m.content && !(m.toolHistory && m.toolHistory.length)) {
          this.messages.splice(this.messages.indexOf(m), 1)
          return
        }
        m.status = 'synced'
      } else {
        this.lastError = '语音回答失败'
        m.content = m.content || '[回答失败] 语音回答失败'
        m.status = 'failed'
        m.error = this.lastError
      }
    },

    /** 清内存（保留持久化）；logout 时调用 */
    clearMemory() {
      // 语音会话依赖登录态，先停（幂等）
      this.stopVoiceSession()
      this.messages = []
      this.lastError = null
      this.streamingIndex = -1
      this.cursor = null
      this.hasMore = false
      this.sessionInitialized = false
      this.activeThreadId = null
      this.highlightedMessageId = null
      this.exitSelection()
    },

    // ============ 多选导出 ============
    /** 进入多选模式并选中触发按钮所在消息 */
    enterSelection(key: string) {
      if (!key) return
      this.selectionMode = true
      this.selectedKeys = [key]
    },

    /** 切换某条消息的选中态 */
    toggleSelection(key: string) {
      if (!key) return
      const i = this.selectedKeys.indexOf(key)
      if (i >= 0) this.selectedKeys.splice(i, 1)
      else this.selectedKeys.push(key)
    },

    /** 退出多选并清空选中 */
    exitSelection() {
      this.selectionMode = false
      this.selectedKeys = []
    },

    isSelected(key: string): boolean {
      return this.selectionMode && this.selectedKeys.includes(key)
    },

    /**
     * 导出选中消息为 .md（图片 base64 内联）。无论成败先 exitSelection 清状态；
     * 单图下载失败降级 '[图片导出失败]' 占位不中断导出；返回 { count } 供组件层
     * 提示（0 = 选中的消息已被清除）。
     */
    async exportSelectedMarkdown(): Promise<{ count: number }> {
      if (this.isExporting) return { count: 0 }
      const keySet = new Set(this.selectedKeys)
      const picked = this.messages.filter((m) => {
        const k = messageKeyOf(m)
        return k !== '' && keySet.has(k)
      })
      const count = picked.length
      this.exitSelection()
      if (count === 0) return { count: 0 }

      this.isExporting = true
      try {
        const md = await buildChatMarkdown(picked, async (url) => {
          try {
            if (url.startsWith('data:')) return url
            const m = url.match(/^asset:\/\/(.+)$/)
            if (!m) return null
            const assetId = m[1]
            let blob = await cacheGet(assetId)
            if (!blob) {
              const threadId = this.activeThreadId
              if (!threadId) return null
              blob = await chatHistoryApi.downloadAsset(threadId, assetId)
              void cachePut(assetId, blob)
            }
            return await blobToDataUrl(blob)
          } catch {
            return null
          }
        })
        saveBlobAs(
          new Blob([md], { type: 'text/markdown;charset=utf-8' }),
          exportMdFileName(),
        )
      } finally {
        this.isExporting = false
      }
      return { count }
    },

    /** 清内存 + 清持久化（用户主动点「清空历史」时调用） */
    async clearAll() {
      const scope = currentScope()
      this.clearMemory()
      if (scope) await this.removeStorage(scope)
    },

    /**
     * 删除选中消息（微信多选删除语义：后端 MySQL + jsonl 真删，刷新不复活）。
     * - number id → 调后端批量删；'local-*' 字符串 id（本次会话内存态）仅前端移除
     * - 后端删除成功后才移除本地（失败保留原消息，异常上抛由组件层提示）
     * - 无论成败先 exitSelection 清多选态（导出同款语义）
     * - 返回 { count }（前端移除条数；0 = 选中的消息已不存在）
     */
    async deleteSelected(): Promise<{ count: number }> {
      if (this.isDeleting) return { count: 0 }
      const keySet = new Set(this.selectedKeys)
      const picked = this.messages.filter((m) => {
        const k = messageKeyOf(m)
        return k !== '' && keySet.has(k)
      })
      const count = picked.length
      this.exitSelection()
      if (count === 0) return { count: 0 }

      const remoteIds = picked
        .map((m) => m.id)
        .filter((id): id is number => typeof id === 'number')
      if (remoteIds.length > 0) {
        const threadId = this.activeThreadId
        if (!threadId) throw new Error('会话未初始化，无法删除服务器消息')
        this.isDeleting = true
        try {
          await chatHistoryApi.deleteMessages(threadId, remoteIds)
        } finally {
          this.isDeleting = false
        }
      }

      // 倒序 splice 防索引位移；本地消息（local-*）后端无记录，仅前端移除
      for (let i = this.messages.length - 1; i >= 0; i--) {
        const k = messageKeyOf(this.messages[i])
        if (k !== '' && keySet.has(k)) this.messages.splice(i, 1)
      }
      return { count }
    },

    onStreamChunk(idx: number, chunk: OpenAIStreamChunk) {
      const choice = chunk.choices?.[0]
      const delta = choice?.delta
      if (!delta) return
      const msg = this.messages[idx]
      if (!msg) return

      // 1. 思考过程流（优先于 content：flag on 时后端同帧双发 content+thinking，
      //    此处消费 thinking 后 return，忽略同帧 content 防双显）
      if (typeof delta.thinking === 'string') {
        if (delta.thinking === '') {
          // 清零信号（on_tool_start 帧，与 tool_status 同帧）：当前思考段归档
          // 进 thinkingHistory，为下一轮思考腾出缓冲；归档后须继续走 tool_status
          // 分支（同帧合并处理，不能 return 吞掉状态帧）
          if (msg.thinking) {
            msg.thinkingHistory = [...(msg.thinkingHistory ?? []), msg.thinking]
            msg.thinking = ''
          }
          if (!delta.tool_status) return
        } else {
          // 首个增量记录用时起点（后续不覆盖）
          if (!msg.thinkingStartTs) msg.thinkingStartTs = Date.now()
          msg.thinking = (msg.thinking ?? '') + delta.thinking
          return
        }
      } else if (delta.thinking === null) {
        // 搬家信号（最终轮 model 调用结束）：最终轮文本双写——归档进 thinkingHistory
        // （折叠区保留完整生成过程，DeepSeek/Claude 同款）+ 拼为正文。content 仅在
        // 后端省略 thinking 字段（8192 预算耗尽后的帧）时累积过文本，拼接即完整正文
        const finalText = msg.thinking ?? ''
        if (finalText) {
          msg.thinkingHistory = [...(msg.thinkingHistory ?? []), finalText]
        }
        msg.content = finalText + (msg.content ?? '')
        msg.thinking = ''
        msg.thinkingDone = true
        if (msg.thinkingStartTs) {
          msg.thinkingElapsedMs = Date.now() - msg.thinkingStartTs
        }
        return
      }

      // 2. 工具调用状态（确保 UI 即时反馈）
      if (delta.tool_status) {
        msg.toolHistory = mergeToolStatus(msg.toolHistory, delta.tool_status as ToolStatus)
        return
      }

      // 2.5 前端 UI 控制带外帧（需求二十三）：ui_* 工具成功信号，直接执行
      //     面板操作（不写 msg 任何字段——不进消息文本、不持久化）
      if (delta.ui_action) {
        this._execUiAction(delta.ui_action)
        return
      }

      // 3. content 文本流（flag off 旧行为 / thinking 预算耗尽后的帧 / error chunk）
      const text = delta.content
      if (!text) return
      // 后端 LLM 异常会发 delta.content 前缀 '[stream error] '
      if (text.startsWith('[stream error] ')) {
        this.lastError = text
        msg.content = `[回答失败] ${text}`
        msg.status = 'failed'
        msg.error = text
        return
      }
      msg.content += text
    },

    /** 从 sidebar 触发的 action 类指令（带 __ACTION__: 前缀） */
    isActionPrompt(text: string): boolean {
      return text.startsWith('__ACTION__:')
    },

    /** ui_action 帧执行（需求二十三）：白名单 switch，未知 action 向前兼容 no-op。
     *  action 语义与 backend app/agent/tool/frontend/tools.py、
     *  app/chat/service.py::_ui_action_payload 三方契约同步 */
    _execUiAction(act: { action: string; view?: string }) {
      const ui = useUiStore()
      const settings = useSettingsStore()
      switch (act.action) {
        case 'open_panel': {
          const v = act.view
          if (v === 'search' || v === 'workspace' || v === 'messages' || v === 'settings') {
            ui.setView(v)
          } else {
            console.warn('[chat] ui_action open_panel: unknown view', v)
          }
          break
        }
        case 'close_panel':
          ui.setView('chat')
          break
        case 'toggle_maximize':
          ui.toggleMaximize()
          break
        case 'minimize_panel':
          settings.setPanelOpen(false)
          break
        case 'toggle_sidebar':
          ui.toggleSidebar()
          break
        default:
          console.warn('[chat] unknown ui_action (ignored):', act)
      }
    },

    // ============ Phase 5: 后端历史拉取 ============

    /** 启动时调用：清理过期 + 旧 tenant scope 迁移 + 加载当前用户历史 */
    async initPersistence() {
      const settings = useSettingsStore()
      await this.purgeExpired()
      const scope = currentScope()
      if (!scope) return // 未登录：App.vue 已 v-if 切到自动登录门，此处防御
      // 一次性迁移：旧 v3_chat_<tenant> → v3_chat_<userId>
      await this.migrateLegacyScope(settings.tenant, scope)

      // Phase 5 新增：后台迁移 localStorage → 后端（首次登录新版前端）
      void this.migrateLegacyToBackend(settings.tenant, scope)

      // 优先拉后端历史；失败 fallback 旧 localStorage
      await this.loadFromBackend(scope)
      if (!this.sessionInitialized) {
        await this.loadFromStorage(scope)
      }
    },

    /** 从后端 cursor 分页拉历史（首屏 PAGE_SIZE 条） */
    async loadFromBackend(scope: string) {
      this.isLoadingInitial = true
      try {
        const page = await chatHistoryApi.listMessagesCursor(scope, {
          pageSize: PAGE_SIZE,
        })
        // service 层 alist_messages_cursor 已 rows.reverse() 返 ASC；前端按 ASC 直接展示
        this.messages = page.items.map(fromBackendMessage)
        this.cursor = page.next_cursor
        this.hasMore = page.has_more
        this.sessionInitialized = true
        this.activeThreadId = scope
      } catch (e) {
        // 后端不可达：fallback localStorage（保留 dev 体验）
        console.warn('[chat] load backend history failed, fallback to localStorage:', e)
        this.lastError = `历史加载失败：${friendlyMessage(e)}`
        this.sessionInitialized = false
      } finally {
        this.isLoadingInitial = false
      }
    },

    /** 上拉加载更早一页（Phase 5） */
    async loadOlderPage() {
      const scope = currentScope()
      if (!scope || !this.hasMore || this.isLoadingOlder || !this.cursor) return
      this.isLoadingOlder = true
      try {
        const page = await chatHistoryApi.listMessagesCursor(scope, {
          before: this.cursor,
          pageSize: PAGE_SIZE,
        })
        // service 已返 ASC；unshift 到列表头保持时序
        const older = page.items.map(fromBackendMessage)
        this.messages.unshift(...older)
        this.cursor = page.next_cursor
        this.hasMore = page.has_more
      } catch (e) {
        // toast + 保留 hasMore=true 允许重试
        this.lastError = `加载更早消息失败：${friendlyMessage(e)}`
      } finally {
        this.isLoadingOlder = false
      }
    },

    /**
     * 跳转辅助：确保 messageId 已加载到 messages 数组中。
     * - 已在内存：立即返回 true
     * - 不在内存：循环 loadOlderPage 直到找到 / hasMore=false / MAX_PAGES 上限
     * - sessionInitialized=false（localStorage fallback 模式）：无法跳转，返 false
     *
     * 返回 false 的语义：该消息确定不在可访问范围，调用方提示用户。
     */
    async ensureMessageLoaded(messageId: number | string): Promise<boolean> {
      // 双键匹配：后端 message.id（int）/ message_uuid（string）
      const hit = (m: ChatMessage) =>
        m.id === messageId || m.message_uuid === messageId
      if (this.messages.some(hit)) return true

      // fallback 模式：本地 optimistic push 的 id 是 'local-<ts>'，无后端稳定 id
      if (!this.sessionInitialized || !this.activeThreadId) return false

      // 循环上拉（带上限保护，防异常情况死循环；20 页 × 30 条 = 600 条历史）
      const MAX_PAGES = 20
      for (let i = 0; i < MAX_PAGES; i++) {
        if (!this.hasMore || !this.cursor || this.isLoadingOlder) return false
        await this.loadOlderPage()
        if (this.messages.some(hit)) return true
      }
      console.warn('[chat] ensureMessageLoaded exceeded MAX_PAGES', messageId)
      return false
    },

    /** 重发失败消息（status='failed'） */
    async retrySend(messageId: string | number) {
      const idx = this.messages.findIndex((m) => m.id === messageId)
      if (idx < 0) return
      const msg = this.messages[idx]
      if (msg.status !== 'failed') return
      // 移除该消息 + 后续 assistant 占位（若有）
      this.messages.splice(idx)
      // 清掉 error，重新发送
      msg.status = undefined
      msg.error = undefined
      // 已上传成功的图片：直接复用 asset:// 协议跳过重新上传
      // （避免重复占用配额 + 重复 trigger ref_count++）
      if (msg.image_asset_ids?.length) {
        await this.sendStream(
          msg.content,
          msg.image_asset_ids.map((id) => `asset://${id}`),
        )
      } else {
        // 上传阶段就失败：msg.images 仍是原始 base64，重新走完整上传
        await this.sendStream(msg.content, msg.images ?? [])
      }
    },

    /**
     * 后台一次性迁移：localStorage 旧数据 → 后端
     * - 检测条件：localStorage 有旧 key 且后端 message_count == 0
     * - 失败：WARN 不阻塞（用户历史保存在 localStorage，下次启动再试）
     */
    async migrateLegacyToBackend(_oldTenant: string, scope: string) {
      try {
        const oldKey = `v3_chat_${_oldTenant}`
        const raw = localStorage.getItem(oldKey) || localStorage.getItem(`v3_chat_${scope}`)
        if (!raw) return
        const data = JSON.parse(raw) as { messages: PersistedMessage[]; savedAt: number }
        if (!data.messages?.length) return

        // 转 ImportMessageItem 格式（含图片 base64 list）
        const importMessages = await Promise.all(
          data.messages.map(async (m) => ({
            role: m.role === 'assistant' ? 'assistant' as const : 'user' as const,
            content: m.content,
            ts: m.ts,
          })),
        )
        // 上传图片（如有）→ 关联到 message_uuid
        // 注：本期简化，图片仅按 base64 内联发送（importMessages 不带 image_blobs）
        // 后续可扩展为多 asset 上传 + import

        const result = await chatHistoryApi.importSessions({
          thread_id: scope,
          messages: importMessages,
        })
        if (result.imported > 0) {
          console.info(
            `[chat] migrated ${result.imported} messages to backend (failed: ${result.failed})`,
          )
          // 迁移成功后清 localStorage（保留 IndexedDB 图片）
          localStorage.removeItem(oldKey)
          localStorage.removeItem(`v3_chat_${scope}`)
        }
      } catch (e) {
        console.warn('[chat] migrate to backend failed (deferred):', e)
      }
    },

    /** 并发上传图片到后端；返 AssetUploadResponse[] */
    async _uploadImages(
      scope: string,
      images: string[],
    ): Promise<AssetUploadResponse[]> {
      const blobs = images.map((b64) => base64ToBlob(b64))
      const results = await Promise.all(
        blobs.map((blob) =>
          chatHistoryApi.uploadAsset(scope, blob, {
            onProgress: () => {
              // 进度回调（InputBar 监听 store 状态展示进度条；本期占位）
            },
          }),
        ),
      )
      return results
    },

    // ============ 持久化（fallback，仅 sessionInitialized=false 时启用）============

    /** 一次性迁移：v3_chat_<oldTenant> → v3_chat_<newScope>；已存在则仅删旧 key */
    async migrateLegacyScope(oldTenant: string, newScope: string) {
      if (!oldTenant || oldTenant === newScope) return
      const oldKey = `v3_chat_${oldTenant}`
      const newKey = `v3_chat_${newScope}`
      try {
        const raw = localStorage.getItem(oldKey)
        if (!raw) return
        if (localStorage.getItem(newKey)) {
          localStorage.removeItem(oldKey)
          return
        }
        localStorage.setItem(newKey, raw)
        localStorage.removeItem(oldKey)
        await migrateImagePrefix(`img_${oldTenant}_`, `img_${newScope}_`)
      } catch (e) {
        console.warn('[chat] migrate legacy scope failed:', e)
      }
    },

    /** 从 localStorage + IndexedDB 加载该 scope 的历史；按消息级 ts 过滤过期 */
    async loadFromStorage(scope: string) {
      const settings = useSettingsStore()
      if (!settings.chatHistoryEnabled) return
      try {
        const raw = localStorage.getItem(`v3_chat_${scope}`)
        if (!raw) return
        const data = JSON.parse(raw) as { messages: PersistedMessage[]; savedAt: number }
        if (!data.messages) return
        const cutoff = Date.now() - settings.chatHistoryRetentionDays * DAY_MS
        const kept = data.messages.filter((m) => (m.ts ?? 0) >= cutoff)

        const restored: ChatMessage[] = await Promise.all(
          kept.map(async (m) => {
            let images: string[] | undefined
            if (m.imageIds?.length) {
              const blobs = await Promise.all(m.imageIds.map((id) => loadImage(id)))
              const validBlobs = blobs.filter((b): b is Blob => !!b)
              if (validBlobs.length) {
                images = await Promise.all(validBlobs.map((b) => blobToBase64(b)))
              }
            }
            const rawHist = m.toolHistory
            const cleanHist = rawHist
              ?.filter((s) => s.state !== 'start')
              .map((s) => ({ ...s, run_id: s.run_id ?? '' }))
            return {
              role: m.role,
              content: m.content,
              ts: m.ts,
              images,
              toolHistory: cleanHist?.length ? cleanHist : undefined,
            }
          }),
        )
        this.messages = restored
      } catch {
        // 静默：quota / private mode / malformed JSON
      }
    },

    /** debounce 写入（流式中调用） */
    scheduleSave(scope: string) {
      if (!useSettingsStore().chatHistoryEnabled) return
      if (saveTimer) clearTimeout(saveTimer)
      saveTimer = setTimeout(() => {
        saveTimer = null
        void this.doSave(scope)
      }, SAVE_DEBOUNCE_MS)
    },

    /** 立即写入（sendStream/sendSync finally 调用） */
    flushSave(scope: string) {
      if (saveTimer) {
        clearTimeout(saveTimer)
        saveTimer = null
      }
      void this.doSave(scope)
    },

    /** 实际写入：base64 → Blob 存 IndexedDB；localStorage 存镜像（imageIds 引用） */
    async doSave(scope: string) {
      if (!useSettingsStore().chatHistoryEnabled) return
      try {
        const persisted: PersistedMessage[] = await Promise.all(
          this.messages.map(async (m) => {
            const imageIds: string[] = []
            if (m.images?.length) {
              for (const b64 of m.images) {
                const id = `img_${scope}_${m.ts ?? Date.now()}_${Math.random()
                  .toString(16)
                  .slice(2, 8)}`
                await saveImage(id, base64ToBlob(b64))
                imageIds.push(id)
              }
            }
            const cleanHist = m.toolHistory?.filter((s) => s.state !== 'start')
            return {
              role: m.role,
              content: m.content,
              ts: m.ts,
              imageIds,
              toolHistory: cleanHist?.length ? cleanHist : undefined,
            }
          }),
        )
        localStorage.setItem(
          `v3_chat_${scope}`,
          JSON.stringify({ messages: persisted, savedAt: Date.now() }),
        )
      } catch (e) {
        console.warn('[chat] persist failed:', e)
      }
    },

    /** 启动时清理：扫描所有 v3_chat_* key，按消息级 ts 过滤；同时删 IndexedDB 图片 */
    async purgeExpired() {
      const retentionDays = useSettingsStore().chatHistoryRetentionDays
      const cutoff = Date.now() - retentionDays * DAY_MS
      for (const key of Object.keys(localStorage)) {
        if (!key.startsWith('v3_chat_')) continue
        try {
          const data = JSON.parse(localStorage.getItem(key) || '{}') as {
            messages?: PersistedMessage[]
          }
          if (!data.messages) continue
          const dropped: string[] = []
          const kept = data.messages.filter((m) => {
            const isOld = (m.ts ?? 0) < cutoff
            if (isOld) dropped.push(...(m.imageIds || []))
            return !isOld
          })
          if (kept.length === 0) {
            const allIds = data.messages.flatMap((m) => m.imageIds || [])
            await deleteImages(allIds)
            localStorage.removeItem(key)
          } else if (dropped.length) {
            await deleteImages(dropped)
            localStorage.setItem(
              key,
              JSON.stringify({ messages: kept, savedAt: Date.now() }),
            )
          }
        } catch {
          // malformed key：跳过
        }
      }
    },

    /** clearAll 时调用：删 localStorage + 删该 scope 全部 IndexedDB 图片 */
    async removeStorage(scope: string) {
      localStorage.removeItem(`v3_chat_${scope}`)
      await deleteByPrefix(`img_${scope}_`)
    },
  },
})
