// 工作空间 Pinia store
// 管理：
// - 当前 tab（四值；当前仅暴露 knowledge/shortcuts——preferences/models 入口已隐藏，代码保留）
// - 三层导航（categories / category_detail / folder_detail）
// - 列表数据 + loading 状态
// - 全屏预览（previewOpen / previewIndex）
// - seed-defaults 首次触发（幂等）
// 注：视图开关由 ui store 的 activeView 统一管理（不在本 store）

import { defineStore, acceptHMRUpdate } from 'pinia'
import { confirmBox } from '@/core/confirm-box'
import { useNotify } from '@/core/notify'
import * as wsApi from '../api'
import type {
  MineruCategory,
  MineruDocument,
  MineruFolder,
  TaskStatus,
  WorkspaceLayer,
  WorkspaceTab,
} from '../types'
import { saveBlobAs } from '@/core/utils/download'

interface WorkspaceState {
  currentTab: WorkspaceTab
  layer: WorkspaceLayer
  /** 'uncategorized' = 虚拟「未分类」条目（id=0, is_virtual=true）；null = 顶层列表 */
  currentCategoryId: number | 'uncategorized' | null
  currentFolderId: number | null
  // 列表数据
  categories: MineruCategory[]
  folders: MineruFolder[]
  documents: MineruDocument[]
  loading: boolean
  // 预览
  previewOpen: boolean
  previewIndex: number
  // 防重复 seed
  seedTriggered: boolean
}

export const useWorkspaceStore = defineStore('workspace', {
  state: (): WorkspaceState => ({
    currentTab: 'knowledge',
    layer: 'categories',
    currentCategoryId: null,
    currentFolderId: null,
    categories: [],
    folders: [],
    documents: [],
    loading: false,
    previewOpen: false,
    previewIndex: 0,
    seedTriggered: false,
  }),

  getters: {
    // 当前文档列表用于预览（仅 documents 数组）
    previewDocumentList(state): MineruDocument[] {
      return state.documents
    },
    // 当前预览的文档
    currentPreviewDoc(state): MineruDocument | null {
      return state.documents[state.previewIndex] || null
    },
    // 面包屑数据
    breadcrumb(state): Array<{ title: string; layer: WorkspaceLayer; categoryId?: number | 'uncategorized' | null; folderId?: number | null }> {
      const items: Array<{ title: string; layer: WorkspaceLayer; categoryId?: number | 'uncategorized' | null; folderId?: number | null }> = [
        { title: '知识库', layer: 'categories' },
      ]
      if (state.layer === 'category_detail' || state.layer === 'folder_detail') {
        // 「未分类」是虚拟条目（categories 里后端注入的是 id=0，与 'uncategorized' 不匹配），须特判显示名
        const catTitle = state.currentCategoryId === 'uncategorized'
          ? '未分类'
          : state.categories.find((c) => c.id === state.currentCategoryId)?.name
            || `知识库#${state.currentCategoryId}`
        items.push({
          title: catTitle,
          layer: 'category_detail',
          categoryId: state.currentCategoryId,
        })
      }
      if (state.layer === 'folder_detail') {
        const folder = state.folders.find((f) => f.id === state.currentFolderId)
        items.push({
          title: folder?.name || `文件夹#${state.currentFolderId}`,
          layer: 'folder_detail',
          categoryId: state.currentCategoryId,
          folderId: state.currentFolderId,
        })
      }
      return items
    },
  },

  actions: {
    // ==========================================
    // tab
    // ==========================================
    setTab(tab: WorkspaceTab) {
      this.currentTab = tab
    },

    // ==========================================
    // 导航
    // ==========================================
    navigateToCategories() {
      this.layer = 'categories'
      this.currentCategoryId = null
      this.currentFolderId = null
      void this.refreshCategories()
    },

    navigateToCategory(categoryId: number | 'uncategorized') {
      this.layer = 'category_detail'
      this.currentCategoryId = categoryId
      this.currentFolderId = null
      void this.refreshCategoryDetail()
    },

    navigateToFolder(folderId: number) {
      this.layer = 'folder_detail'
      this.currentFolderId = folderId
      void this.refreshFolderDetail()
    },

    // ==========================================
    // 刷新列表
    // ==========================================
    async refreshCategories() {
      this.loading = true
      try {
        this.categories = await wsApi.listCategories()
      } catch (e) {
        useNotify().error('加载知识库列表失败', { category: 'workspace', code: 'workspace.category.load_failed' })
        console.error('[workspace] listCategories failed:', e)
      } finally {
        this.loading = false
      }
    },

    async refreshCategoryDetail() {
      if (!this.currentCategoryId) return
      this.loading = true
      try {
        if (this.currentCategoryId === 'uncategorized') {
          // 虚拟「未分类」条目：无 folders（虚拟条目无文件夹），仅查 category_id IS NULL 文档
          this.folders = []
          this.documents = await wsApi.listDocuments(null, null, true)
        } else {
          const [folders, docs] = await Promise.all([
            wsApi.listFolders(this.currentCategoryId, null),
            wsApi.listDocuments(this.currentCategoryId, null),
          ])
          this.folders = folders
          this.documents = docs
        }
      } catch (e) {
        useNotify().error('加载知识库内容失败', { category: 'workspace', code: 'workspace.category.load_content_failed' })
        console.error('[workspace] refreshCategoryDetail failed:', e)
      } finally {
        this.loading = false
      }
    },

    async refreshFolderDetail() {
      // 虚拟「未分类」条目（'uncategorized'）无 folders，进不到 folder_detail 层；此处 narrow 后再调
      if (typeof this.currentCategoryId !== 'number' || !this.currentFolderId) return
      this.loading = true
      try {
        this.documents = await wsApi.listDocuments(
          this.currentCategoryId,
          this.currentFolderId,
        )
      } catch (e) {
        useNotify().error('加载文件夹内容失败', { category: 'workspace', code: 'workspace.folder.load_failed' })
        console.error('[workspace] refreshFolderDetail failed:', e)
      } finally {
        this.loading = false
      }
    },

    // ==========================================
    // seed-defaults（首次 open 幂等触发）
    // ==========================================
    async ensureSeedDefaults() {
      if (this.seedTriggered) return
      this.seedTriggered = true
      try {
        await wsApi.seedDefaultCategories()
      } catch (e) {
        // 静默失败，不阻塞工作空间打开
        console.warn('[workspace] seed-defaults failed (non-fatal):', e)
      }
    },

    // ==========================================
    // 知识库 CRUD
    // ==========================================
    async createCategory(body: Parameters<typeof wsApi.createCategory>[0]): Promise<MineruCategory | null> {
      try {
        const cat = await wsApi.createCategory(body)
        useNotify().success(`知识库「${cat.name}」已创建`, { category: 'workspace', code: 'workspace.category.created' })
        await this.refreshCategories()
        return cat
      } catch (e: unknown) {
        const status = (e as { status?: number }).status
        const detail = (e as { detail?: unknown }).detail
        if (status === 409) {
          // 后端区分错误码：category_name_taken=同名；category_code_taken=显式传 code 冲突
          const errCode = (detail as { code?: string } | undefined)?.code
          if (errCode === 'category_name_taken') {
            useNotify().error('同名知识库已存在，请更换名称', { category: 'workspace', code: 'workspace.category.duplicate' })
          } else {
            useNotify().error('知识库创建冲突，请重试', { category: 'workspace', code: 'workspace.category.conflict' })
          }
        } else if (status === 422 && detail) {
          useNotify().error('参数校验失败', { category: 'workspace', code: 'workspace.category.invalid' })
        } else {
          useNotify().error('创建知识库失败', { category: 'workspace', code: 'workspace.category.create_failed' })
        }
        console.error('[workspace] createCategory failed:', e)
        return null
      }
    },

    async editCategory(
      id: number,
      body: Parameters<typeof wsApi.updateCategory>[1],
    ): Promise<MineruCategory | null> {
      try {
        const cat = await wsApi.updateCategory(id, body)
        useNotify().success(`知识库「${cat.name}」已更新`, { category: 'workspace', code: 'workspace.category.updated' })
        await this.refreshCategories()
        return cat
      } catch (e: unknown) {
        const status = (e as { status?: number }).status
        const detail = (e as { detail?: unknown }).detail
        if (status === 404) {
          useNotify().error('知识库不存在或已被删除', { category: 'workspace', code: 'workspace.category.not_found' })
        } else if (status === 409) {
          // 改名撞同企业唯一约束（含他人 private 库，本地列表可能看不到）
          const errCode = (detail as { code?: string } | undefined)?.code
          if (errCode === 'category_name_taken') {
            useNotify().error('同名知识库已存在，请更换名称', { category: 'workspace', code: 'workspace.category.duplicate' })
          } else {
            useNotify().error('知识库修改冲突，请重试', { category: 'workspace', code: 'workspace.category.conflict' })
          }
        } else if (status === 422) {
          useNotify().error('参数校验失败（名称不能为空或类型错误）', { category: 'workspace', code: 'workspace.category.invalid' })
        } else if (status === 403) {
          useNotify().error('无权修改此知识库', { category: 'workspace', code: 'workspace.category.forbidden' })
        } else {
          useNotify().error('修改知识库失败', { category: 'workspace', code: 'workspace.category.update_failed' })
        }
        console.error('[workspace] editCategory failed:', e)
        return null
      }
    },

    async deleteCategory(id: number, name: string): Promise<boolean> {
      try {
        await confirmBox(
          `删除知识库「${name}」？旗下文档将自动归入「未分类」。`,
          '确认删除',
          { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
        )
      } catch {
        return false
      }
      try {
        const res = await wsApi.deleteCategory(id)
        useNotify().success(`已删除；${res.affected_documents} 篇文档归入未分类`, { category: 'workspace', code: 'workspace.category.deleted' })
        await this.refreshCategories()
        return true
      } catch (e) {
        useNotify().error('删除失败', { category: 'workspace', code: 'workspace.category.delete_failed' })
        console.error('[workspace] deleteCategory failed:', e)
        return false
      }
    },

    // ==========================================
    // 文件夹 CRUD
    // ==========================================
    async createFolder(body: Parameters<typeof wsApi.createFolder>[0]): Promise<MineruFolder | null> {
      try {
        const folder = await wsApi.createFolder(body)
        useNotify().success(`文件夹「${folder.name}」已创建`, { category: 'workspace', code: 'workspace.folder.created' })
        if (this.currentCategoryId) {
          await this.refreshCategoryDetail()
        }
        return folder
      } catch (e: unknown) {
        const status = (e as { status?: number }).status
        if (status === 409) {
          useNotify().error('同名文件夹已存在', { category: 'workspace', code: 'workspace.folder.duplicate' })
        } else if (status === 400) {
          useNotify().error('文件夹最多 1 层嵌套', { category: 'workspace', code: 'workspace.folder.nesting_exceeded' })
        } else {
          useNotify().error('创建文件夹失败', { category: 'workspace', code: 'workspace.folder.create_failed' })
        }
        console.error('[workspace] createFolder failed:', e)
        return null
      }
    },

    async deleteFolder(id: number, name: string): Promise<boolean> {
      try {
        await confirmBox(
          `删除文件夹「${name}」？旗下文档将移到「未分类」。`,
          '确认删除',
          { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
        )
      } catch {
        return false
      }
      try {
        const res = await wsApi.deleteFolder(id)
        useNotify().success(`已删除；${res.affected_documents} 篇文档移到「未分类」`, { category: 'workspace', code: 'workspace.folder.deleted' })
        if (this.currentCategoryId) {
          await this.refreshCategoryDetail()
        }
        return true
      } catch (e) {
        useNotify().error('删除失败', { category: 'workspace', code: 'workspace.folder.delete_failed' })
        console.error('[workspace] deleteFolder failed:', e)
        return false
      }
    },

    // ==========================================
    // 文档删除 / 移动
    // ==========================================
    async deleteDocument(documentId: number, title: string): Promise<boolean> {
      try {
        await confirmBox(
          `删除文档「${title}」？此操作不可恢复。`,
          '确认删除',
          { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
        )
      } catch {
        return false
      }
      try {
        await wsApi.deleteDocuments([documentId])
        useNotify().success('已删除', { category: 'workspace', code: 'workspace.document.deleted' })
        await this._refreshCurrentLayer()
        return true
      } catch (e) {
        useNotify().error('删除失败', { category: 'workspace', code: 'workspace.document.delete_failed' })
        console.error('[workspace] deleteDocument failed:', e)
        return false
      }
    },

    async moveDocument(documentId: number, folderId: number | null, targetCategoryId: number): Promise<boolean> {
      try {
        await wsApi.moveDocument(documentId, { folder_id: folderId, target_category_id: targetCategoryId })
        await this._refreshCurrentLayer()
        return true
      } catch (e: unknown) {
        const status = (e as { status?: number }).status
        if (status === 400) {
          useNotify().error('目标文件夹不属于目标知识库', { category: 'workspace', code: 'workspace.move.cross_category' })
        } else if (status === 404) {
          useNotify().error('文档或文件夹不存在', { category: 'workspace', code: 'workspace.move.not_found' })
        } else {
          useNotify().error('移动失败', { category: 'workspace', code: 'workspace.move.failed' })
        }
        console.error('[workspace] moveDocument failed:', e)
        return false
      }
    },

    // ==========================================
    // 文件夹编辑（改名 + 跨分类移动）
    // ==========================================
    async renameFolder(folderId: number, name: string): Promise<boolean> {
      try {
        await wsApi.updateFolder(folderId, { name })
        useNotify().success('文件夹已重命名', { category: 'workspace', code: 'workspace.folder.renamed' })
        await this._refreshCurrentLayer()
        return true
      } catch (e: unknown) {
        const status = (e as { status?: number }).status
        if (status === 409) {
          useNotify().error('同名文件夹已存在', { category: 'workspace', code: 'workspace.folder.duplicate' })
        } else if (status === 404) {
          useNotify().error('文件夹不存在', { category: 'workspace', code: 'workspace.folder.not_found' })
        } else {
          useNotify().error('重命名失败', { category: 'workspace', code: 'workspace.folder.rename_failed' })
        }
        console.error('[workspace] renameFolder failed:', e)
        return false
      }
    },

    async moveFolder(folderId: number, targetCategoryId: number): Promise<boolean> {
      try {
        await wsApi.moveFolder(folderId, { target_category_id: targetCategoryId })
        useNotify().success('文件夹已移动', { category: 'workspace', code: 'workspace.folder.moved' })
        // 若正浏览被移动文件夹内部，退回分类层（原 folder 已不在当前分类）
        if (this.layer === 'folder_detail' && this.currentFolderId === folderId) {
          this.layer = 'category_detail'
          this.currentFolderId = null
        }
        await this._refreshCurrentLayer()
        return true
      } catch (e: unknown) {
        const status = (e as { status?: number }).status
        if (status === 400) {
          useNotify().error('目标分类不存在或根层已有同名文件夹', { category: 'workspace', code: 'workspace.folder.move_conflict' })
        } else if (status === 404) {
          useNotify().error('文件夹不存在', { category: 'workspace', code: 'workspace.folder.not_found' })
        } else {
          useNotify().error('移动失败', { category: 'workspace', code: 'workspace.folder.move_failed' })
        }
        console.error('[workspace] moveFolder failed:', e)
        return false
      }
    },

    // ==========================================
    // 导出
    // ==========================================
    async exportCategory(categoryId: number, _name?: string): Promise<void> {
      try {
        const { blob, filename, documentCount } = await wsApi.exportCategory(categoryId)
        saveBlobAs(blob, filename)
        useNotify().success(`已导出 ${documentCount} 篇文档`, { category: 'workspace', code: 'workspace.export.category_done' })
      } catch (e) {
        const status = (e as { status?: number }).status
        if (status === 400) {
          useNotify().error('文档过多（超过 100 篇），请按文件夹分批导出', { category: 'workspace', code: 'workspace.export.too_many' })
        } else {
          useNotify().error('导出失败', { category: 'workspace', code: 'workspace.export.category_failed' })
        }
        console.error('[workspace] exportCategory failed:', e)
      }
    },

    async exportFolder(folderId: number, _name?: string): Promise<void> {
      try {
        const { blob, filename, documentCount } = await wsApi.exportFolder(folderId)
        saveBlobAs(blob, filename)
        useNotify().success(`已导出 ${documentCount} 篇文档`, { category: 'workspace', code: 'workspace.export.folder_done' })
      } catch (e) {
        useNotify().error('导出失败', { category: 'workspace', code: 'workspace.export.folder_failed' })
        console.error('[workspace] exportFolder failed:', e)
      }
    },

    async downloadDocument(documentId: number): Promise<void> {
      try {
        const { blob, filename } = await wsApi.downloadDocumentRaw(documentId)
        saveBlobAs(blob, filename)
      } catch (e) {
        useNotify().error('下载失败', { category: 'workspace', code: 'workspace.document.download_failed' })
        console.error('[workspace] downloadDocument failed:', e)
      }
    },

    // ==========================================
    // 上传
    // ==========================================
    // 上传完成后轮询任务状态直到 ready/failed，返回最终任务快照
    // 调用方根据 already_ingested / existing_category_id 决定提示文案
    async uploadDocument(
      file: File,
      opts: { categoryId?: number | null; folderId?: number | null; visibility?: 'public' | 'private' },
      onProgress?: (percent: number) => void,
    ): Promise<TaskStatus | null> {
      try {
        const res = await wsApi.uploadDocumentAsync(file, {
          ...opts,
          onUploadProgress: onProgress,
        })
        // 轮询任务状态：解析大文件可能耗时，超时 5min（pollTaskUntilDone 内部上限）
        const status = await wsApi.pollTaskUntilDone(res.task_id)
        return status
      } catch (e: unknown) {
        const status = (e as { status?: number }).status
        if (status === 413) {
          useNotify().error('文件过大', { category: 'workspace', code: 'workspace.upload.oversize' })
        } else if (status === 415) {
          useNotify().error('不支持的格式', { category: 'workspace', code: 'workspace.upload.unsupported' })
        } else if (e instanceof Error && e.message === 'task poll timeout') {
          useNotify().warning(`${file.name} 解析超时，请稍后在任务列表查看`, { category: 'workspace', code: 'workspace.upload.parse_timeout' })
        } else {
          useNotify().error('上传失败', { category: 'workspace', code: 'workspace.upload.failed' })
        }
        console.error('[workspace] uploadDocument failed:', e)
        return null
      }
    },

    // ==========================================
    // 预览
    // ==========================================
    openPreview(documentId: number) {
      const idx = this.documents.findIndex((d) => d.document_id === documentId)
      if (idx < 0) return
      this.previewIndex = idx
      this.previewOpen = true
    },

    closePreview() {
      this.previewOpen = false
    },

    nextPreview() {
      if (this.previewIndex < this.documents.length - 1) {
        this.previewIndex++
      }
    },

    prevPreview() {
      if (this.previewIndex > 0) {
        this.previewIndex--
      }
    },

    // ==========================================
    // 内部
    // ==========================================
    async _refreshCurrentLayer() {
      if (this.layer === 'categories') {
        await this.refreshCategories()
      } else if (this.layer === 'category_detail') {
        await this.refreshCategoryDetail()
      } else if (this.layer === 'folder_detail') {
        await this.refreshFolderDetail()
      }
    },
  },
})

// Pinia HMR：store 文件改动后热更新到已存在的实例
// 缺失这段会导致新增 action 在 dev 模式不生效（需手动重启 dev server）
if (import.meta.hot) {
  import.meta.hot.accept(acceptHMRUpdate(useWorkspaceStore, import.meta.hot))
}
