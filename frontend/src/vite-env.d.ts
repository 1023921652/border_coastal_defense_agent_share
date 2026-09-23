/// <reference types="vite/client" />

// .env 编译期配置声明（core/config.ts 消费；变量清单见根目录 .env.example）
interface ImportMetaEnv {
  /** 后端 API 基地址；'' = 同源（SPA 走 vite proxy） */
  readonly VITE_API_URL?: string
  /** 调试模式（更多 console 日志） */
  readonly VITE_DEBUG_MODE?: string
  /** 聊天历史持久化开关初始值（运行期可在设置面板改） */
  readonly VITE_CHAT_HISTORY_ENABLED?: string
  /** 聊天历史保留天数初始值，[0,365] */
  readonly VITE_CHAT_HISTORY_RETENTION_DAYS?: string
  /** 图片上传大小上限 MB */
  readonly VITE_UPLOAD_MAX_IMAGE_MB?: string
  /** 文档上传大小上限 MB */
  readonly VITE_UPLOAD_MAX_DOC_MB?: string
  /** SSE 流式超时毫秒数 */
  readonly VITE_SSE_TIMEOUT_MS?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
