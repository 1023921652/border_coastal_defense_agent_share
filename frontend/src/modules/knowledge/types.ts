// 知识库域协议类型（与后端 schemas.py 对齐）
// 三层结构：知识库 (Category) → 文件夹 (Folder) → 文档 (Document)；
// 兄弟子模块 workspace / document 共用本文件（跨树禁止，共享上移父模块）

export type Visibility = 'public' | 'private'

export interface MineruCategory {
  id: number
  code: string
  name: string
  description?: string | null
  sort_order: number
  visibility: Visibility
  owner_user_id?: number | null
  document_count: number
  created_at?: string | null
  updated_at?: string | null
  /**
   * True=虚拟「未分类」条目（DB 无真实分类行，由后端 service 在
   * category_id IS NULL 文档存在时注入）。前端禁用编辑/删除按钮。
   * id=0 + code='uncategorized' 是 sentinel。
   */
  is_virtual?: boolean
}

export interface MineruFolder {
  id: number
  category_id: number
  parent_folder_id?: number | null
  name: string
  sort_order: number
  visibility: Visibility
  owner_user_id?: number | null
  document_count: number
  created_at?: string | null
  updated_at?: string | null
}

export interface MineruDocument {
  document_id: number
  document_title: string
  chapter_count: number
  total_chars: number
  category_id?: number | null
  category_name?: string | null
  folder_id?: number | null
  folder_name?: string | null
  visibility?: Visibility
  owner_user_id?: number | null
}

// 创建/更新载荷
export interface CreateCategoryBody {
  // code 字段移除：后端自动生成 cat_<8位hex>
  name: string
  description?: string
  sort_order?: number
  visibility?: Visibility
}

export interface UpdateCategoryBody {
  name?: string
  description?: string | null
  sort_order?: number
  visibility?: Visibility
}

export interface CreateFolderBody {
  category_id: number
  parent_folder_id?: number | null
  name: string
  sort_order?: number
  // 注意：visibility 不在此处指定。文件夹自动继承父 category 的 visibility。
}

export interface UpdateFolderBody {
  name?: string
  sort_order?: number
  // 注意：visibility 不可单独改。改 category 的 visibility 会 cascade 同步子 folder。
}

export interface MoveDocumentBody {
  folder_id: number | null
  target_category_id: number
}

export interface BatchMoveBody {
  document_ids: number[]
  folder_id: number | null
  target_category_id: number
}

export interface MoveFolderBody {
  target_category_id: number
}

// 操作结果
export interface DeleteResult {
  deleted: boolean
  category_id?: number
  folder_id?: number
  affected_documents: number
}

export interface MoveResult {
  updated: boolean
  document_id: number
  folder_id: number | null
  category_id: number
}

export interface MoveFolderResult {
  updated: boolean
  folder_id: number
  target_category_id: number
}

export interface BatchResult {
  updated: number[]
  failed: Array<{ document_id: number; reason?: string; error?: string }>
  updated_count: number
  failed_count: number
}

export interface MarkdownResult {
  document_id: number
  document_title: string
  markdown: string
  chapter_count: number
}

// 工作空间 tab 类型
export type WorkspaceTab = 'knowledge' | 'shortcuts' | 'preferences' | 'models'

// ============ 用户偏好档案（preferences tab；GET/PUT /v1/user-preferences）============

export interface PreferenceProfile {
  content: string
  updated_at: string | null
  max_chars: number
}

// ============ 模型 token 用量（models tab；GET /v1/auth/me/token-usage） ============
export type Granularity = 'day' | 'month' | 'year'

export interface UsageTotals {
  input_tokens: number
  output_tokens: number
  total_tokens: number
  requests: number
}

export interface PeriodUsage {
  period: string
  input_tokens: number
  output_tokens: number
  total_tokens: number
  requests: number
}

export interface ModelUsage {
  model: string
  totals: UsageTotals
  today: UsageTotals
  series: PeriodUsage[]
  last_used_at: string | null
}

export interface TokenUsageOut {
  granularity: Granularity
  total: UsageTotals
  today: UsageTotals
  current_period: UsageTotals
  series: PeriodUsage[]
  models: ModelUsage[]
  updated_at: string | null
}

// 企业级汇总（GET /v1/auth/enterprises/{eid}/token-usage；需 usage:enterprise scope）
export interface TopUserUsage {
  user_id: number
  username: string
  total_tokens: number
  requests: number
  last_used_at: string | null
}

export interface EnterpriseTokenUsageOut {
  granularity: Granularity
  total: UsageTotals
  current_period: UsageTotals
  series: PeriodUsage[]
  models: ModelUsage[]
  top_users: TopUserUsage[]
  user_count: number
  updated_at: string | null
}

// 工作空间层级
export type WorkspaceLayer = 'categories' | 'category_detail' | 'folder_detail'

// ============ 上传（async task） ============
export interface UploadOptions {
  categoryId?: number | null
  folderId?: number | null
  visibility?: 'public' | 'private'
  onUploadProgress?: (percent: number) => void
  signal?: AbortSignal
}

export interface TaskStatus {
  task_id: string
  state: string // pending | parsing | ingesting | ready | failed
  document_id?: number | null
  progress: number
  error?: string | null
  already_ingested?: boolean
  existing_category_id?: number | null
}

// ============ 导出 zip ============
export interface ExportResult {
  blob: Blob
  filename: string
  documentCount: number
}

// ============ 文档解析预览（不入库） ============
// 与 backend/app/agent/rag/schemas.py::DocumentRawPreviewResponse 对齐
// POST /v1/mineru_rag/parse/raw 响应：MinerU 原始 .md + 图片 base64 inline
export interface RawImageItem {
  sha: string
  /** `data:image/{mime};base64,...`，可直接做 <img src> 或 markdown 替换 */
  data_url: string
  mime: string
  size_bytes: number
}

export interface DocumentRawPreviewResponse {
  document_title: string
  /** MinerU 输出的原始 .md 文件内容（含表格 HTML 标签） */
  markdown: string
  images: RawImageItem[]
  image_count: number
  /** markdown 字符数（前端展示用） */
  size_bytes: number
}
