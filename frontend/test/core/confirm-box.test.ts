// confirmBox 包装单测：EP 确认框打开期间挂起低优先级快捷键
//
// 断言三件事：
// - pushSuspend 先于 ElMessageBox.confirm 调用（挂起不迟到）
// - resolve（确认）与 reject（取消）路径都必然 popSuspend（finally 兜底）
// - 取消语义透传：reject 向上抛（与原生 ElMessageBox.confirm 一致）
import { describe, it, expect, beforeEach, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  confirm: vi.fn(),
  pushSuspend: vi.fn(),
  popSuspend: vi.fn(),
}))

vi.mock('element-plus', () => ({
  ElMessageBox: { confirm: mocks.confirm },
}))

vi.mock('@/core/keyboard/registry', () => ({
  pushSuspend: mocks.pushSuspend,
  popSuspend: mocks.popSuspend,
}))

import { confirmBox } from '@/core/confirm-box'

beforeEach(() => {
  mocks.confirm.mockReset()
  mocks.pushSuspend.mockReset()
  mocks.popSuspend.mockReset()
})

describe('confirmBox', () => {
  it('确认路径：pushSuspend 先于 confirm，resolve 后 popSuspend', async () => {
    mocks.confirm.mockResolvedValue(undefined)
    await confirmBox('确定吗？', '提示', { type: 'warning' })

    expect(mocks.confirm).toHaveBeenCalledWith('确定吗？', '提示', { type: 'warning' })
    expect(mocks.pushSuspend).toHaveBeenCalledTimes(1)
    expect(mocks.popSuspend).toHaveBeenCalledTimes(1)
    // 顺序：挂起必须发生在打开确认框之前（否则存在穿透窗口）
    expect(mocks.pushSuspend.mock.invocationCallOrder[0]).toBeLessThan(
      mocks.confirm.mock.invocationCallOrder[0],
    )
    expect(mocks.popSuspend.mock.invocationCallOrder[0]).toBeGreaterThan(
      mocks.confirm.mock.invocationCallOrder[0],
    )
  })

  it('取消路径：reject 向上抛，popSuspend 仍被调用（finally 兜底）', async () => {
    mocks.confirm.mockRejectedValue(new Error('cancel'))
    await expect(confirmBox('确定吗？', '提示')).rejects.toThrow('cancel')
    expect(mocks.popSuspend).toHaveBeenCalledTimes(1)
  })

  it('confirm 抛异常（非用户取消）：popSuspend 同样兜底', async () => {
    mocks.confirm.mockImplementation(() => {
      throw new Error('boom')
    })
    await expect(confirmBox('x', 'y')).rejects.toThrow('boom')
    expect(mocks.popSuspend).toHaveBeenCalledTimes(1)
  })
})
