// workspace store renameFolder / moveFolder / breadcrumb 单元测试
//
// 覆盖：
// - renameFolder 成功：API 调用 + 成功通知 + 当前层刷新 + 返 true
// - renameFolder 409：同名中文提示 + 返 false + 不刷新
// - moveFolder 400 / 404：错误分支提示 + 返 false
// - moveFolder 成功且正浏览被移文件夹内部：layer 退回 category_detail + folderId 清空
// - moveFolder 成功且浏览其他层：仅刷新、导航态不变
// - breadcrumb：「未分类」虚拟条目显示「未分类」（不落 `知识库#uncategorized` 兜底）
// - breadcrumb：普通分类显示分类名（防回归）
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

// ============ mock 依赖（vi.hoisted 让 factory 可引用）============
const mocks = vi.hoisted(() => ({
  updateFolder: vi.fn(),
  moveFolderApi: vi.fn(),
  listCategories: vi.fn(),
  listFolders: vi.fn(),
  listDocuments: vi.fn(),
  notifySuccess: vi.fn(),
  notifyError: vi.fn(),
  notifyWarning: vi.fn(),
}))

vi.mock('@/modules/knowledge/api', () => ({
  updateFolder: (...a: unknown[]) => mocks.updateFolder(...a),
  moveFolder: (...a: unknown[]) => mocks.moveFolderApi(...a),
  listCategories: (...a: unknown[]) => mocks.listCategories(...a),
  listFolders: (...a: unknown[]) => mocks.listFolders(...a),
  listDocuments: (...a: unknown[]) => mocks.listDocuments(...a),
}))
vi.mock('@/core/notify', () => ({
  useNotify: () => ({
    success: mocks.notifySuccess,
    error: mocks.notifyError,
    warning: mocks.notifyWarning,
  }),
}))
vi.mock('@/core/utils/download', () => ({ saveBlobAs: vi.fn() }))
vi.mock('element-plus', () => ({ ElMessageBox: { confirm: vi.fn() } }))

// 必须在 mock 之后导入
import { useWorkspaceStore } from '@/modules/knowledge/workspace/store'

// ============ helpers ============
// 仿 axios 错误形态（store 用 (e as { status?: number }).status 分支）
function apiError(status: number): unknown {
  return Object.assign(new Error(`http ${status}`), { status })
}

describe('workspace store renameFolder / moveFolder', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    for (const key of Object.keys(mocks) as Array<keyof typeof mocks>) {
      mocks[key].mockReset()
    }
    // _refreshCurrentLayer 各分支的列表加载兜底
    mocks.listCategories.mockResolvedValue([])
    mocks.listFolders.mockResolvedValue([])
    mocks.listDocuments.mockResolvedValue([])
  })

  it('renameFolder 成功：调 API + 成功通知 + 当前层刷新 + 返 true', async () => {
    mocks.updateFolder.mockResolvedValue({})
    const s = useWorkspaceStore()
    const ok = await s.renameFolder(7, '新名字')
    expect(ok).toBe(true)
    expect(mocks.updateFolder).toHaveBeenCalledWith(7, { name: '新名字' })
    expect(mocks.notifySuccess).toHaveBeenCalled()
    expect(mocks.listCategories).toHaveBeenCalled() // categories 层刷新
  })

  it('renameFolder 409：同名提示 + 返 false + 不刷新', async () => {
    mocks.updateFolder.mockRejectedValue(apiError(409))
    const s = useWorkspaceStore()
    const ok = await s.renameFolder(7, '重名')
    expect(ok).toBe(false)
    expect(mocks.notifyError).toHaveBeenCalledWith('同名文件夹已存在', expect.anything())
    expect(mocks.listCategories).not.toHaveBeenCalled()
  })

  it('moveFolder 400：目标冲突提示 + 返 false', async () => {
    mocks.moveFolderApi.mockRejectedValue(apiError(400))
    const s = useWorkspaceStore()
    const ok = await s.moveFolder(7, 2)
    expect(ok).toBe(false)
    expect(mocks.notifyError).toHaveBeenCalledWith('目标分类不存在或根层已有同名文件夹', expect.anything())
  })

  it('moveFolder 404：不存在提示 + 返 false', async () => {
    mocks.moveFolderApi.mockRejectedValue(apiError(404))
    const s = useWorkspaceStore()
    const ok = await s.moveFolder(7, 2)
    expect(ok).toBe(false)
    expect(mocks.notifyError).toHaveBeenCalledWith('文件夹不存在', expect.anything())
  })

  it('moveFolder 成功且正浏览被移文件夹：退回 category_detail 并刷新', async () => {
    mocks.moveFolderApi.mockResolvedValue({ updated: true, folder_id: 7, target_category_id: 2 })
    const s = useWorkspaceStore()
    s.layer = 'folder_detail'
    s.currentFolderId = 7
    s.currentCategoryId = 1
    const ok = await s.moveFolder(7, 2)
    expect(ok).toBe(true)
    expect(s.layer).toBe('category_detail')
    expect(s.currentFolderId).toBeNull()
    expect(mocks.listFolders).toHaveBeenCalled() // category_detail 层刷新
  })

  it('moveFolder 成功且浏览其他层：导航态不变，仅刷新', async () => {
    mocks.moveFolderApi.mockResolvedValue({ updated: true, folder_id: 7, target_category_id: 2 })
    const s = useWorkspaceStore()
    s.layer = 'categories'
    const ok = await s.moveFolder(7, 2)
    expect(ok).toBe(true)
    expect(s.layer).toBe('categories')
    expect(mocks.listCategories).toHaveBeenCalled()
  })
})

describe('workspace store breadcrumb getter', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('「未分类」虚拟条目：第二级显示「未分类」（categories 空也不落兜底文案）', () => {
    const s = useWorkspaceStore()
    s.layer = 'category_detail'
    s.currentCategoryId = 'uncategorized'
    s.categories = []
    expect(s.breadcrumb).toHaveLength(2)
    expect(s.breadcrumb[1]).toMatchObject({
      title: '未分类',
      layer: 'category_detail',
      categoryId: 'uncategorized',
    })
  })

  it('普通分类：第二级显示分类名（防回归）', () => {
    const s = useWorkspaceStore()
    s.layer = 'category_detail'
    s.currentCategoryId = 3
    // getter 只读 id/name；partial 对象足够（虚拟条目 id=0 与数字分类同列也不应误匹配）
    s.categories = [
      { id: 0, name: '未分类', is_virtual: true },
      { id: 3, name: '规章制度' },
    ] as never
    expect(s.breadcrumb).toHaveLength(2)
    expect(s.breadcrumb[1]).toMatchObject({ title: '规章制度', categoryId: 3 })
  })
})
