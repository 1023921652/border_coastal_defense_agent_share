// 文档解析和上传弹窗 store
// - 双 Tab：parse（单文档预览解析，不入库）/ upload（批量入库）
// - 解析结果：MinerU 原始 markdown + 图片 base64
// - 上传列表：每文件独立进度 + 状态机（pending/uploading/parsing/ready/failed/deduped）
//
// 与 stores/workspace.ts 区别：workspace 管「已入库资源 CRUD」，本 store 管「弹窗 UI 状态」
import { defineStore, acceptHMRUpdate } from 'pinia'
import { useNotify } from '@/core/notify'
import { randomUuid } from '@/core/utils/uuid'
import * as docApi from '../api'
import * as wsApi from '../api'
import type { DocumentRawPreviewResponse } from '../types'

export type DialogTab = 'parse' | 'upload'

export type FileStage =
  | 'pending' // 已选，未提交
  | 'uploading' // 上传中（onUploadProgress 触发）
  | 'parsing' // 已上传，后端解析中（pollTaskUntilDone 轮询）
  | 'ready' // 全部完成
  | 'failed' // 失败
  | 'deduped' // dedup 命中（already_ingested=true）

export interface UploadFileItem {
  id: string // 前端生成的 uuid，用作 :key
  file: File
  progress: number // 0-100
  stage: FileStage
  error?: string // stage='failed' 时的友好描述
  taskId?: string
  documentId?: number
  alreadyIngested?: boolean
}

interface State {
  open: boolean
  activeTab: DialogTab
  // parse tab
  parseFile: File | null
  parsing: boolean
  parseResult: DocumentRawPreviewResponse | null
  parseError: string | null
  // upload tab
  uploadFiles: UploadFileItem[]
  showTargetDialog: boolean // 二级弹窗
  targetCategoryId: number | null
  targetFolderId: number | null
}

export const useDocumentDialogStore = defineStore('documentDialog', {
  state: (): State => ({
    open: false,
    activeTab: 'parse',
    parseFile: null,
    parsing: false,
    parseResult: null,
    parseError: null,
    uploadFiles: [],
    showTargetDialog: false,
    targetCategoryId: null,
    targetFolderId: null,
  }),
  getters: {
    canSubmitUpload: (s) => s.uploadFiles.length > 0 && s.targetCategoryId !== null,
    uploading: (s) =>
      s.uploadFiles.some((f) => f.stage === 'uploading' || f.stage === 'parsing'),
    summary: (s) => {
      const acc = { success: 0, failed: 0, deduped: 0 }
      for (const f of s.uploadFiles) {
        if (f.stage === 'ready') acc.success++
        else if (f.stage === 'failed') acc.failed++
        else if (f.stage === 'deduped') acc.deduped++
      }
      return acc
    },
  },
  actions: {
    openDialog(tab: DialogTab = 'parse') {
      this.open = true
      this.activeTab = tab
    },
    closeDialog() {
      // 关闭即清空，避免下次打开看到上次脏数据
      this.open = false
      this.parseFile = null
      this.parseResult = null
      this.parseError = null
      this.parsing = false
      this.uploadFiles = []
      this.showTargetDialog = false
      this.targetCategoryId = null
      this.targetFolderId = null
    },
    setTab(tab: DialogTab) {
      this.activeTab = tab
    },
    // ============ parse tab ============
    setParseFile(file: File | null) {
      this.parseFile = file
      this.parseResult = null
      this.parseError = null
    },
    async runParse() {
      if (!this.parseFile) return
      this.parsing = true
      this.parseError = null
      this.parseResult = null
      try {
        this.parseResult = await docApi.parseDocumentRaw(this.parseFile)
      } catch (e: unknown) {
        const status = (e as { status?: number }).status
        if (status === 413) this.parseError = '文件过大（上限 50MB）'
        else if (status === 415) this.parseError = '不支持的文件格式'
        else if (status === 422) this.parseError = '解析失败：MinerU 输出异常'
        else if (status === 429) this.parseError = '解析请求过于频繁，请稍后再试'
        else this.parseError = '解析失败，请重试'
        console.error('[documentDialog] runParse failed:', e)
      } finally {
        this.parsing = false
      }
    },
    // ============ upload tab ============
    addFiles(files: File[]) {
      for (const f of files) {
        if (f.size > 50 * 1024 * 1024) {
          useNotify().warning(`「${f.name}」超过 50MB，已跳过`, { category: 'workspace', code: 'workspace.upload.oversize' })
          continue
        }
        this.uploadFiles.push({
          id: randomUuid(),
          file: f,
          progress: 0,
          stage: 'pending',
        })
      }
    },
    removeFile(id: string) {
      this.uploadFiles = this.uploadFiles.filter((f) => f.id !== id)
    },
    openTargetDialog() {
      if (!this.uploadFiles.length) {
        useNotify().warning('请先上传文件', { category: 'workspace', code: 'workspace.upload.empty' })
        return
      }
      this.showTargetDialog = true
    },
    setTarget(categoryId: number, folderId: number | null) {
      this.targetCategoryId = categoryId
      this.targetFolderId = folderId
    },
    async submitUpload() {
      if (!this.targetCategoryId) return
      this.showTargetDialog = false
      // 串行：后端 rate_limit_mineru_ingest_per_min 限流，并发会触发 429
      for (const item of this.uploadFiles) {
        if (item.stage !== 'pending') continue
        item.stage = 'uploading'
        item.progress = 0
        try {
          const res = await wsApi.uploadDocumentAsync(item.file, {
            categoryId: this.targetCategoryId,
            folderId: this.targetFolderId,
            onUploadProgress: (p) => {
              item.progress = p
            },
          })
          item.taskId = res.task_id
          item.stage = 'parsing'
          const final = await wsApi.pollTaskUntilDone(res.task_id)
          if (final.state === 'failed') {
            item.stage = 'failed'
            item.error = final.error || '解析失败'
            continue
          }
          if (final.already_ingested) {
            item.stage = 'deduped'
            item.documentId = final.document_id ?? undefined
          } else {
            item.stage = 'ready'
            item.documentId = final.document_id ?? undefined
          }
          item.progress = 100
        } catch (e: unknown) {
          item.stage = 'failed'
          const msg = (e as Error)?.message
          if (msg === 'task poll timeout') item.error = '解析超时'
          else {
            const st = (e as { status?: number }).status
            if (st === 413) item.error = '文件过大'
            else if (st === 415) item.error = '不支持的格式'
            else item.error = '上传失败'
          }
          console.error('[documentDialog] upload failed:', e)
        }
      }
      // 汇总提示
      const s = this.summary
      const parts: string[] = []
      if (s.success) parts.push(`成功 ${s.success}`)
      if (s.deduped) parts.push(`已存在 ${s.deduped}`)
      if (s.failed) parts.push(`失败 ${s.failed}`)
      if (s.failed === 0) {
        useNotify().success(`上传完成：${parts.join(' / ')}`, { category: 'workspace', code: 'workspace.upload.batch_done' })
      } else {
        useNotify().warning(`上传完成：${parts.join(' / ')}`, { category: 'workspace', code: 'workspace.upload.batch_partial' })
      }
    },
  },
})

// Pinia HMR：与 workspace.ts / auth.ts 同模式，避免 dev 模式新增 action 不生效
if (import.meta.hot) {
  import.meta.hot.accept(acceptHMRUpdate(useDocumentDialogStore, import.meta.hot))
}
