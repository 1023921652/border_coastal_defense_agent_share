// ElMessageBox.confirm 统一包装：打开期间挂起低优先级快捷键。
//
// EP messagebox 挂 body 顶层（焦点不在 Panel 根内，焦点归属门控已天然屏蔽
// global/panel 类），pushSuspend 额外兜底 view 类与 allowInInput 项——
// 确认框开着时按 Ctrl+B / Ctrl+1-5 不应穿透误触。
// resolve / reject 语义与 ElMessageBox.confirm 完全一致（确认 resolve，取消 reject）。
import { ElMessageBox, type ElMessageBoxOptions } from 'element-plus'
import { pushSuspend, popSuspend } from '@/core/keyboard/registry'

export async function confirmBox(
  message: string,
  title: string,
  options?: ElMessageBoxOptions,
): Promise<void> {
  const suspendId = 'el-message-box'
  pushSuspend(suspendId)
  try {
    await ElMessageBox.confirm(message, title, options)
  } finally {
    popSuspend(suspendId)
  }
}
