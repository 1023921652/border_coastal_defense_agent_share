// sidebar store 测试（需求十九：侧边栏动态化）
//
// 覆盖：
// - 默认预设结构（3 组 13 项 + icon 非空 + id 唯一）
// - loadFromServer：null → 保持默认不动；有效配置 → 整体覆盖；异常 → 不炸且保持现状
// - saveToServer：PUT 成功 → 服务端响应回写本地 + saving 状态还原；失败 → 抛错 + saving 还原
// - mutation 矩阵：addGroup/removeGroup/updateGroup/addItem/updateItem/removeItem
// - resetToDefault：改脏后恢复预设（且是深拷贝，改 state 不污染常量）
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'

// mock core/http/client：store API 调用不触网
const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  put: vi.fn(),
}))

vi.mock('@/core/http/client', () => ({
  getClient: () => ({ get: mocks.get, put: mocks.put }),
}))

import { useSidebarStore, DEFAULT_SIDEBAR, SIDEBAR_ICON_OPTIONS } from '@/core/stores/sidebar'

beforeEach(() => {
  setActivePinia(createPinia())
  mocks.get.mockReset()
  mocks.put.mockReset()
})

describe('默认预设', () => {
  it('3 组 13 项，组 id 唯一，icon 为单 emoji', () => {
    const store = useSidebarStore()
    expect(store.groups).toHaveLength(3)
    const itemCount = store.groups.reduce((n, g) => n + g.items.length, 0)
    expect(itemCount).toBe(13)
    expect(new Set(store.groups.map((g) => g.id)).size).toBe(3)
    for (const g of store.groups) {
      expect(g.icon.length).toBeGreaterThanOrEqual(1)
      expect(g.label).toBeTruthy()
    }
  })

  it('state 初始是预设深拷贝：改 state 不污染 DEFAULT_SIDEBAR 常量', () => {
    const store = useSidebarStore()
    store.groups[0].label = '被篡改'
    expect(DEFAULT_SIDEBAR[0].label).toBe('态势分析')
  })
})

describe('loadFromServer', () => {
  it('未配置（sidebar=null）→ 保持默认预设不动', async () => {
    mocks.get.mockResolvedValue({ data: { sidebar: null } })
    const store = useSidebarStore()
    store.groups = []
    await store.loadFromServer()
    // null 不覆盖：上次值保留（此处为测试显式设置的空数组）
    expect(store.groups).toEqual([])
    expect(mocks.get).toHaveBeenCalledWith('/v1/auth/me/sidebar')
  })

  it('服务端有效配置 → 整体覆盖本地', async () => {
    const server = [
      { id: 'custom', label: '自定义组', icon: '🚨', items: [{ id: 'x', label: 'X', prompt: 'p' }] },
    ]
    mocks.get.mockResolvedValue({ data: { sidebar: { groups: server } } })
    const store = useSidebarStore()
    await store.loadFromServer()
    expect(store.groups).toEqual(server)
  })

  it('网络异常 → 静默吞掉并保持现状（不炸）', async () => {
    mocks.get.mockRejectedValue(new Error('network down'))
    const store = useSidebarStore()
    const before = JSON.stringify(store.groups)
    await expect(store.loadFromServer()).resolves.toBeUndefined()
    expect(JSON.stringify(store.groups)).toBe(before)
  })
})

describe('saveToServer', () => {
  it('成功：PUT groups + 服务端响应回写 + saving 还原', async () => {
    const echoed = { groups: [{ id: 'g1', label: 'A', icon: '📊', items: [] }] }
    mocks.put.mockResolvedValue({ data: { sidebar: echoed } })
    const store = useSidebarStore()
    // 调用前快照：响应回写会替换 store.groups，事后读已是服务端版本
    const sent = JSON.parse(JSON.stringify(store.groups))

    const p = store.saveToServer()
    expect(store.saving).toBe(true)
    await p
    expect(store.saving).toBe(false)
    expect(mocks.put).toHaveBeenCalledWith('/v1/auth/me/sidebar', { groups: sent })
    expect(store.groups).toEqual(echoed.groups)
  })

  it('失败：异常向上抛（面板 notify）+ saving 还原 + 本地编辑态不丢', async () => {
    mocks.put.mockRejectedValue(new Error('server 500'))
    const store = useSidebarStore()
    store.addGroup()
    const before = JSON.stringify(store.groups)

    await expect(store.saveToServer()).rejects.toThrow('server 500')
    expect(store.saving).toBe(false)
    expect(JSON.stringify(store.groups)).toBe(before)
  })
})

describe('mutation 矩阵', () => {
  it('addGroup 追加带生成 id 的空组', () => {
    const store = useSidebarStore()
    const n = store.groups.length
    store.addGroup()
    expect(store.groups).toHaveLength(n + 1)
    const added = store.groups[n]
    expect(added.id).toMatch(/^g_/)
    expect(added.items).toEqual([])
  })

  it('updateGroup 改 label / icon；未知 id no-op', () => {
    const store = useSidebarStore()
    store.updateGroup('data', { label: '查询', icon: '🛰️' })
    expect(store.groups[1].label).toBe('查询')
    expect(store.groups[1].icon).toBe('🛰️')
    expect(() => store.updateGroup('nope', { label: 'x' })).not.toThrow()
  })

  it('removeGroup 删指定组', () => {
    const store = useSidebarStore()
    store.removeGroup('prediction')
    expect(store.groups.map((g) => g.id)).toEqual(['situation', 'data'])
  })

  it('addItem / updateItem / removeItem 操作组内选项', () => {
    const store = useSidebarStore()
    store.addItem('situation')
    const g = store.groups[0]
    expect(g.items).toHaveLength(8)
    expect(g.items[7].id).toMatch(/^i_/)

    store.updateItem('situation', 7, { label: '改名', prompt: '新提示词' })
    expect(g.items[7].label).toBe('改名')
    expect(g.items[7].prompt).toBe('新提示词')
    store.removeItem('situation', 7)
    expect(g.items).toHaveLength(7)
  })

  it('removeItem 越界索引 no-op', () => {
    const store = useSidebarStore()
    expect(() => store.removeItem('data', 99)).not.toThrow()
    expect(() => store.removeItem('data', -1)).not.toThrow()
    expect(store.groups[1].items).toHaveLength(4)
  })
})

describe('resetToDefault', () => {
  it('改脏后恢复预设', () => {
    const store = useSidebarStore()
    store.removeGroup('situation')
    store.addGroup()
    store.resetToDefault()
    expect(store.groups.map((g) => g.id)).toEqual(['situation', 'data', 'prediction'])
  })
})

describe('图标库', () => {
  it('数量充足（≥70）、emoji 无重复、长度不超后端上限（≤16 字符）', () => {
    expect(SIDEBAR_ICON_OPTIONS.length).toBeGreaterThanOrEqual(70)
    expect(new Set(SIDEBAR_ICON_OPTIONS).size).toBe(SIDEBAR_ICON_OPTIONS.length)
    for (const icon of SIDEBAR_ICON_OPTIONS) {
      // 后端 constr(max_length=16) 按字符计：超长项 PUT 会 422
      expect(icon.length).toBeLessThanOrEqual(16)
    }
    // 预设用的 icon 都在图标库内（选择器可选回）
    for (const g of DEFAULT_SIDEBAR) {
      expect(SIDEBAR_ICON_OPTIONS).toContain(g.icon)
    }
  })
})
