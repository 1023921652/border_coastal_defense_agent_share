// WorkspacePanel 三级列表键盘漫游组件测试
//
// 覆盖（列表容器 tabindex + role=listbox + aria-activedescendant 范式）：
// - 渲染：卡片经 attrs 继承拿到 id=ba-v3-ws-item-* / role=option / aria-selected
// - ↑/↓/Home/End 移动 is-roving-active 高亮 + aria-activedescendant 跟随
// - Enter 激活：category→navigateToCategory（虚拟库传 'uncategorized'）/
//   folder→navigateToFolder / document→openPreview（category_detail 层索引接续 folders）
// - Delete 删除（分发到 store delete*）
// - Backspace 返回上级（面包屑后退）
// - 层级切换 watch → roving.reset()（高亮回未漫游态）
//
// store / api / notify 全 mock；ui store 走真 Pinia（默认态即可）。
// el-* 组件未注册（vitest 无 auto-import 插件）→ 渲染为未知元素，不影响断言。
import { describe, it, expect, beforeEach, beforeAll, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick, reactive } from 'vue'
import { createPinia, setActivePinia } from 'pinia'

// ============ mock：workspace store（state 经 reactive 代理支持层内变更） ============
const mocks = vi.hoisted(() => ({
  navigateToCategory: vi.fn(),
  navigateToFolder: vi.fn(),
  navigateToCategories: vi.fn(),
  openPreview: vi.fn(),
  deleteCategory: vi.fn(),
  deleteFolder: vi.fn(),
  deleteDocument: vi.fn(),
  refreshCategories: vi.fn(),
  ensureSeedDefaults: vi.fn(),
  state: null as unknown as {
    layer: string
    loading: boolean
    currentTab: string
    currentCategoryId: number | string | null
    categories: unknown[]
    folders: unknown[]
    documents: unknown[]
  },
}))

vi.mock('@/modules/knowledge/workspace/store', () => ({
  useWorkspaceStore: () => ({
    get layer() {
      return mocks.state.layer
    },
    get loading() {
      return mocks.state.loading
    },
    get currentTab() {
      return mocks.state.currentTab
    },
    get currentCategoryId() {
      return mocks.state.currentCategoryId
    },
    get categories() {
      return mocks.state.categories
    },
    get folders() {
      return mocks.state.folders
    },
    get documents() {
      return mocks.state.documents
    },
    // Breadcrumb 渲染必需（空数组隐藏返回按钮，不影响 Backspace 键测试）
    breadcrumb: [],
    navigateToCategory: mocks.navigateToCategory,
    navigateToFolder: mocks.navigateToFolder,
    navigateToCategories: mocks.navigateToCategories,
    openPreview: mocks.openPreview,
    deleteCategory: mocks.deleteCategory,
    deleteFolder: mocks.deleteFolder,
    deleteDocument: mocks.deleteDocument,
    refreshCategories: mocks.refreshCategories,
    ensureSeedDefaults: mocks.ensureSeedDefaults,
  }),
}))

vi.mock('@/modules/knowledge/api', () => ({
  getFolder: vi.fn(async () => ({})),
  listFolders: vi.fn(async () => []),
}))

vi.mock('@/core/notify', () => ({
  useNotify: () => ({ success: vi.fn(), warning: vi.fn(), error: vi.fn() }),
}))

// 必须在 mock 之后导入
import WorkspacePanel from '@/modules/knowledge/workspace/components/WorkspacePanel.vue'

beforeAll(() => {
  Element.prototype.scrollIntoView = vi.fn()
})

const initialState = {
  layer: 'categories',
  loading: false,
  currentTab: 'knowledge',
  currentCategoryId: null as number | string | null,
  categories: [
    { id: 1, name: '公开库', slug: 'pub', description: '', visibility: 'public', document_count: 3, is_virtual: false },
    { id: 2, name: '未分类', slug: 'uncategorized', description: '', visibility: 'public', document_count: 0, is_virtual: true },
  ],
  folders: [] as unknown[],
  documents: [] as unknown[],
}

function mountPanel() {
  return mount(WorkspacePanel, {
    global: {
      plugins: [createPinia()],
      // 重型子面板不参与漫游断言，stub 掉（静态 import 仍执行，仅不渲染）
      stubs: { TabBar: true, ModelsPanel: true, PreferencesPanel: true, ShortcutsPanel: true },
    },
  })
}

beforeEach(() => {
  setActivePinia(createPinia())
  mocks.state = reactive(JSON.parse(JSON.stringify(initialState)))
  Object.values(mocks).forEach((m) => {
    if (typeof m === 'function' && 'mockClear' in m) (m as ReturnType<typeof vi.fn>).mockClear()
  })
})

// ============ 渲染与 a11y 属性 ============
describe('渲染', () => {
  it('列表容器 role=listbox + tabindex，卡片经 attrs 继承 id/role/aria-selected', () => {
    const w = mountPanel()
    const list = w.find('.ba-v3-workspace-list')
    expect(list.attributes('role')).toBe('listbox')
    expect(list.attributes('tabindex')).toBe('0')
    const cards = w.findAll('.ba-v3-workspace-card')
    expect(cards).toHaveLength(2)
    expect(cards[0]!.attributes('id')).toBe('ba-v3-ws-item-0')
    expect(cards[0]!.attributes('role')).toBe('option')
    expect(cards[0]!.attributes('aria-selected')).toBe('false')
  })
})

// ============ 方向键漫游 ============
describe('方向键漫游', () => {
  it('ArrowDown/ArrowUp 移动高亮并更新 aria-activedescendant', async () => {
    const w = mountPanel()
    const list = w.find('.ba-v3-workspace-list')
    await list.trigger('keydown', { key: 'ArrowDown' })
    let cards = w.findAll('.ba-v3-workspace-card')
    expect(cards[0]!.classes()).toContain('is-roving-active')
    expect(cards[1]!.classes()).not.toContain('is-roving-active')
    expect(list.attributes('aria-activedescendant')).toBe('ba-v3-ws-item-0')

    await list.trigger('keydown', { key: 'ArrowDown' })
    cards = w.findAll('.ba-v3-workspace-card')
    expect(cards[0]!.classes()).not.toContain('is-roving-active')
    expect(cards[1]!.classes()).toContain('is-roving-active')

    await list.trigger('keydown', { key: 'ArrowUp' })
    cards = w.findAll('.ba-v3-workspace-card')
    expect(cards[0]!.classes()).toContain('is-roving-active')
  })

  it('Home/End 跳边界，两端循环', async () => {
    const w = mountPanel()
    const list = w.find('.ba-v3-workspace-list')
    await list.trigger('keydown', { key: 'End' })
    expect(list.attributes('aria-activedescendant')).toBe('ba-v3-ws-item-1')
    await list.trigger('keydown', { key: 'ArrowDown' }) // 循环回首
    expect(list.attributes('aria-activedescendant')).toBe('ba-v3-ws-item-0')
    await list.trigger('keydown', { key: 'Home' })
    expect(list.attributes('aria-activedescendant')).toBe('ba-v3-ws-item-0')
  })
})

// ============ Enter 激活 ============
describe('Enter 激活', () => {
  it('categories 层：普通库传 id，虚拟库传 uncategorized', async () => {
    const w = mountPanel()
    const list = w.find('.ba-v3-workspace-list')
    await list.trigger('keydown', { key: 'ArrowDown' })
    await list.trigger('keydown', { key: 'Enter' })
    expect(mocks.navigateToCategory).toHaveBeenCalledWith(1)
    await list.trigger('keydown', { key: 'ArrowDown' })
    await list.trigger('keydown', { key: 'Enter' })
    expect(mocks.navigateToCategory).toHaveBeenCalledWith('uncategorized')
  })

  it('category_detail 层：folder 与 document 激活（document 索引接续 folders）', async () => {
    mocks.state.layer = 'category_detail'
    mocks.state.currentCategoryId = 1
    mocks.state.folders = [
      { id: 11, name: '文件夹A', visibility: 'public', document_count: 2 },
    ]
    mocks.state.documents = [
      { document_id: 101, document_title: '文档1', chapter_count: 3, total_chars: 100 },
    ]
    const w = mountPanel()
    const list = w.find('.ba-v3-workspace-list')
    await list.trigger('keydown', { key: 'ArrowDown' })
    expect(list.attributes('aria-activedescendant')).toBe('ba-v3-ws-item-0')
    await list.trigger('keydown', { key: 'Enter' })
    expect(mocks.navigateToFolder).toHaveBeenCalledWith(11)

    await list.trigger('keydown', { key: 'ArrowDown' })
    expect(list.attributes('aria-activedescendant')).toBe('ba-v3-ws-item-1')
    await list.trigger('keydown', { key: 'Enter' })
    expect(mocks.openPreview).toHaveBeenCalledWith(101)
  })
})

// ============ Delete / Backspace ============
describe('Delete / Backspace', () => {
  it('Delete 分发到 store deleteCategory（id + name）', async () => {
    const w = mountPanel()
    const list = w.find('.ba-v3-workspace-list')
    await list.trigger('keydown', { key: 'ArrowDown' })
    await list.trigger('keydown', { key: 'Delete' })
    expect(mocks.deleteCategory).toHaveBeenCalledWith(1, '公开库')
  })

  it('category_detail 层 Delete 命中 document（索引接续）分发 deleteDocument', async () => {
    mocks.state.layer = 'category_detail'
    mocks.state.currentCategoryId = 1
    mocks.state.folders = [
      { id: 11, name: '文件夹A', visibility: 'public', document_count: 0 },
    ]
    mocks.state.documents = [
      { document_id: 101, document_title: '文档1', chapter_count: 0, total_chars: 0 },
    ]
    const w = mountPanel()
    const list = w.find('.ba-v3-workspace-list')
    await list.trigger('keydown', { key: 'ArrowDown' })
    await list.trigger('keydown', { key: 'ArrowDown' })
    await list.trigger('keydown', { key: 'Delete' })
    expect(mocks.deleteDocument).toHaveBeenCalledWith(101, '文档1')
  })

  it('Backspace 面包屑后退（category_detail → navigateToCategories）', async () => {
    mocks.state.layer = 'category_detail'
    mocks.state.currentCategoryId = 1
    const w = mountPanel()
    await w.find('.ba-v3-workspace-list').trigger('keydown', { key: 'Backspace' })
    expect(mocks.navigateToCategories).toHaveBeenCalledTimes(1)
  })
})

// ============ 层级切换重置 ============
describe('层级切换重置', () => {
  it('layer 变化后高亮回未漫游态（aria-activedescendant 清空）', async () => {
    const w = mountPanel()
    const list = w.find('.ba-v3-workspace-list')
    await list.trigger('keydown', { key: 'ArrowDown' })
    expect(list.attributes('aria-activedescendant')).toBe('ba-v3-ws-item-0')

    mocks.state.layer = 'category_detail'
    mocks.state.currentCategoryId = 1
    mocks.state.folders = []
    mocks.state.documents = []
    await nextTick()

    expect(list.attributes('aria-activedescendant')).toBeUndefined()
    expect(w.findAll('.ba-v3-workspace-card.is-roving-active')).toHaveLength(0)
  })
})
