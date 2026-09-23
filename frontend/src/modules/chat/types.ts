// chat 域类型：OpenAI 兼容协议 + 内部渲染消息 + 语音 ASR + 会话历史检索
// （Sidebar* / embed SDK 类型在 app 域，见 src/app/types.ts）

// ============ 工具调用状态 ============
// 后端把 LangGraph on_tool_start/end/error 翻译成业务文案
// 通过 OpenAI chunk 自定义字段 delta.tool_status 推送；OpenWebUI 等忽略未知字段
export interface ToolStatus {
  name: string
  label: string
  state: 'start' | 'end' | 'error'
  detail?: string         // 仅 error 时填（错误消息截断 200 字 / '中断' / '已取消'）
  run_id: string          // LangGraph 事件 run_id；同一次 tool 调用的 start/end/error 共享
                          // 空串时（旧后端 / 测试环境）按 name 退化 keying
}

// 内部渲染用消息（store / 复用）；与 OpenAI 协议在 api 层做映射
export interface ChatMessage {
  id?: string | number           // 后端 message.id（int）/ 前端临时 'local-...'
  message_uuid?: string
  role: 'user' | 'assistant' | 'system'
  content: string
  images?: string[]              // 渲染 URL：data URL / blob URL / asset 协议 / 后端 URL
  image_asset_ids?: string[]     // 后端持久化引用（asset://<id> 协议）
  ts?: number
  toolHistory?: ToolStatus[]     // 按 run_id 索引；并行多 tool 一行一个；上限 20 条
                                 // 流式中 + 结束后都显示；持久化时过滤 start 态（脏数据）
  thinking?: string              // 当前轮流式思考缓冲（delta.thinking 增量追加）
  thinkingHistory?: string[]     // 已完成思考分段（on_tool_start 清零信号时归档；
                                 // 一段 = 一次工具调用轮的原因说明）
  thinkingDone?: boolean         // 收到 delta.thinking=null 搬家信号后 true（自动折叠，
                                 // 标题转「已思考（用时N秒）」）
  thinkingStartTs?: number       // 首个思考增量到达时间戳（用时计算起点；后续增量不覆盖）
  thinkingElapsedMs?: number     // 思考总用时（null 搬家 / 中断兜底时一次性计算）
  status?: 'pending' | 'uploading' | 'streaming' | 'synced' | 'failed'
  error?: string                 // status='failed' 时填友好的错误描述
}

// ============ OpenAI 兼容协议（/v1/chat/completions） ============
export type OpenAIRole = 'system' | 'user' | 'assistant'
export type OpenAIContentPart =
  | { type: 'text'; text: string }
  | { type: 'image_url'; image_url: { url: string } }

export interface OpenAIMessage {
  role: OpenAIRole
  content: string | OpenAIContentPart[]
  name?: string
}

export interface OpenAIChatRequest {
  model: string
  messages: OpenAIMessage[]
  stream: boolean
  metadata?: { chat_id?: string }
}

export interface OpenAIChatResponse {
  id: string
  object: 'chat.completion'
  created: number
  model: string
  choices: Array<{
    index: number
    message: { role: 'assistant'; content: string }
    finish_reason: 'stop'
  }>
  // 后端 _build_response 恒填 0；保留类型供未来接入真实 usage
  usage: { prompt_tokens: number; completion_tokens: number; total_tokens: number }
}

export interface OpenAIStreamChunk {
  id: string
  object: 'chat.completion.chunk'
  created: number
  model: string
  choices: Array<{
    index: number
    delta: {
      role?: 'assistant'
      content?: string
      tool_status?: ToolStatus
      /** 思考过程协议：增量 string（同帧还有 content，thinking 优先消费）/ null 搬家
       * （thinking 搬为正文）/ ''（清零，当前段归档进 thinkingHistory） */
      thinking?: string | null
      /** 前端 UI 控制带外帧（需求二十三）：main agent 的 ui_* 工具成功后由后端
       * 附带下发（action = open_panel/close_panel/toggle_maximize/minimize_panel/
       * toggle_sidebar，open_panel 带目标 view）；只驱动面板操作，不进消息文本 */
      ui_action?: { action: string; view?: string }
    }
    finish_reason: string | null
  }>
}

export interface OpenAIErrorBody {
  message: string
  type: string  // 'invalid_request_error' | 'api_error' | 'internal_error' | 'rate_limit_error' | 'not_found'
  code: string | null
  param: string | null
}

// ============ chat history（/v1/chat/sessions/*） ============
export interface SessionListItem {
  thread_id: string
  title: string | null
  title_edited: boolean
  tags: string[]
  pinned: boolean
  archived: boolean
  message_count: number
  last_user_msg_snippet: string | null
  last_assistant_msg_snippet: string | null
  keywords: string | null
  created_at: string
  last_message_at: string
}

export interface SessionListPage {
  total: number
  page: number
  page_size: number
  items: SessionListItem[]
}

export interface SessionDetail extends SessionListItem {}

export interface MessageItemDTO {
  id: number
  message_uuid: string
  role: 'user' | 'assistant'  // 后端列表端点已过滤 tool role 与带 tool_calls 的 assistant
  content_text: string
  created_at: string
  image_asset_ids?: string[]
  image_thumbs?: Record<string, string>  // asset_id → thumb_small_url
}

export interface MessageListPage {
  total: number
  page: number
  page_size: number
  items: MessageItemDTO[]
}

export interface MessageCursorPage {
  items: MessageItemDTO[]
  has_more: boolean
  next_cursor: string | null
}

export interface AssetUploadResponse {
  asset_id: string
  sha256: string
  mime: string
  size: number
  width: number | null
  height: number | null
  duration_ms: number | null
  thumb_small_url: string | null
  thumb_large_url: string | null
  dedup_hit: boolean
}

export interface AssetDeleteResult {
  deleted: boolean
  asset_id: string
  ref_count: number | null
}

export interface ImportMessageItem {
  role: 'user' | 'assistant'
  content: string
  ts?: number
}

export interface ImportReq {
  thread_id?: string
  title?: string
  messages: ImportMessageItem[]
}

export interface ImportResult {
  thread_id: string
  imported: number
  failed: number
  errors: string[]
}

// ============ chat history search（POST /v1/chat/messages/search）============
export interface SearchResultItem {
  thread_id: string
  thread_title: string | null
  message_id: number
  role: 'user' | 'assistant'  // 后端搜索端点已过滤 tool role
  content_snippet: string  // 后端已注入 <mark>keyword</mark>
  created_at: string       // ISO 8601
}

export interface SearchResultPage {
  total: number
  page: number
  page_size: number
  items: SearchResultItem[]
}
