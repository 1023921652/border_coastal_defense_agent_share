// Sidebar 组件测试（需求二十一：分组手风琴联动）
//
// 覆盖：
// - 初始仅第一组展开
// - 手风琴核心回归：展开另一组 → 原展开组自动折叠
// - 点击已展开组 → 全部折叠
// - groups 整体替换（保存回写/加载新配置）→ 展开组失效时重置为新首组
// - 选项点击消费链路：setPanelOpen + setView + chat.sendStream(prompt)
//
// mock settings/ui/chat 三 store（避免持久化副作用；chat spy 断言发送链路），
// sidebar store 用真 Pinia（groups 渲染与热替换是被测对象）。
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { nextTick } from 'vue'
import { mount } from '@vue/test-utils'
import { setActivePinia, createPinia } from 'pinia'

const mocks = vi.hoisted(() => ({
  setPanelOpen: vi.fn(),
  setView: vi.fn(),
  isActionPrompt: vi.fn().mockReturnValue(false),
  sendStream: vi.fn().mockResolvedValue(undefined),
}))

vi.mock('@/core/stores/settings', () => ({
  useSettingsStore: () => ({ setPanelOpen: mocks.setPanelOpen }),
}))

vi.mock('@/core/stores/ui', () => ({
  useUiStore: () => ({ setView: mocks.setView }),
}))

vi.mock('@/modules/chat/store', () => ({
  useChatStore: () => ({
    isActionPrompt: mocks.isActionPrompt,
    sendStream: mocks.sendStream,
  }),
}))

import Sidebar from '@/app/components/Sidebar.vue'
import { useSidebarStore } from '@/core/stores/sidebar'

function mountSidebar() {
  return mount(Sidebar)
}

function headers(wrapper: ReturnType<typeof mount>) {
  return wrapper.findAll('.ba-v3-sidebar-header')
}

function taskBlocks(wrapper: ReturnType<typeof mount>) {
  return wrapper.findAll('.ba-v3-sidebar-tasks')
}

function expandedCount(wrapper: ReturnType<typeof mount>): number {
  return taskBlocks(wrapper).filter((b) => b.classes().includes('show')).length
}

beforeEach(() => {
  setActivePinia(createPinia())
  mocks.setPanelOpen.mockClear()
  mocks.setView.mockClear()
  mocks.isActionPrompt.mockClear().mockReturnValue(false)
  mocks.sendStream.mockClear().mockResolvedValue(undefined)
})

describe('手风琴联动', () => {
  it('初始仅第一组展开', () => {
    const wrapper = mountSidebar()
    expect(headers(wrapper)).toHaveLength(3)
    expect(expandedCount(wrapper)).toBe(1)
    expect(taskBlocks(wrapper)[0].classes()).toContain('show')
    wrapper.unmount()
  })

  it('展开另一组 → 原展开组自动折叠（核心回归）', async () => {
    const wrapper = mountSidebar()
    await headers(wrapper)[1].trigger('click')
    expect(taskBlocks(wrapper)[1].classes()).toContain('show')
    expect(taskBlocks(wrapper)[0].classes()).not.toContain('show')
    expect(expandedCount(wrapper)).toBe(1)
    wrapper.unmount()
  })

  it('点击已展开组 → 全部折叠', async () => {
    const wrapper = mountSidebar()
    await headers(wrapper)[0].trigger('click')
    expect(expandedCount(wrapper)).toBe(0)
    wrapper.unmount()
  })

  it('groups 整体替换且展开组被删 → 重置为新首组展开', async () => {
    const sidebar = useSidebarStore()
    const wrapper = mountSidebar()
    // 展开第二组（data）
    await headers(wrapper)[1].trigger('click')
    expect(taskBlocks(wrapper)[1].classes()).toContain('show')

    // 模拟保存回写：新配置里 data 组已不存在
    sidebar.groups = [
      { id: 'new_first', label: '新首组', icon: '🚨', items: [] },
      { id: 'situation', label: '态势分析', icon: '📊', items: [] },
    ]
    await nextTick()

    const blocks = taskBlocks(wrapper)
    expect(blocks[0].classes()).toContain('show') // 新首组
    expect(blocks[1].classes()).not.toContain('show')
    expect(expandedCount(wrapper)).toBe(1)
    wrapper.unmount()
  })

  it('groups 整体替换但展开组仍存在 → 展开态保留（不跳动）', async () => {
    const sidebar = useSidebarStore()
    const wrapper = mountSidebar()
    await headers(wrapper)[1].trigger('click') // data 展开

    sidebar.groups = [
      { id: 'situation', label: '态势', icon: '📊', items: [] },
      { id: 'data', label: '数据', icon: '🔍', items: [] },
    ]
    await nextTick()
    // data 仍是第二组且保持展开
    expect(taskBlocks(wrapper)[1].classes()).toContain('show')
    wrapper.unmount()
  })
})

describe('选项点击消费链路', () => {
  it('普通 prompt：setPanelOpen + setView(chat) + sendStream(prompt)', async () => {
    const wrapper = mountSidebar()
    await headers(wrapper)[0].trigger('click') // 第一组已展开，直接点选项
    const task = wrapper.findAll('.ba-v3-sidebar-task')[0]
    await task.trigger('click')
    await nextTick()

    expect(mocks.setPanelOpen).toHaveBeenCalledWith(true)
    expect(mocks.setView).toHaveBeenCalledWith('chat')
    expect(mocks.sendStream).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('__ACTION__ 协议项：不发送聊天（handleAction 分支）', async () => {
    mocks.isActionPrompt.mockReturnValue(true)
    const wrapper = mountSidebar()
    const task = wrapper.findAll('.ba-v3-sidebar-task')[0]
    await task.trigger('click')

    expect(mocks.sendStream).not.toHaveBeenCalled()
    expect(mocks.setPanelOpen).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
