// notifications 模块装配：把增强通知实现注册进 core/notify 网关
// （app/bootstrap.ts 在装配期调用，SPA 与 embed 双形态共用）
import { registerNotifier } from '@/core/notify'
import { enhancedNotifier } from './notify-impl'

export function installNotifications(): void {
  registerNotifier(enhancedNotifier)
}
