// library mode 入口：DefenseAssistant.init({apiUrl, tenant, ...})
// 宿主页 <script src="defense-assistant.js"></script>
// 然后 new DefenseAssistant({ apiUrl: '...', tenant: 'yinchuan', primaryColor: '#xxx' })
import { createApp, h, type App } from 'vue'
import { createPinia } from 'pinia'
import ElementPlus from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import 'element-plus/dist/index.css'
import '../styles/theme.scss'

import Panel from './components/Panel.vue'
import Fab from './components/Fab.vue'
import { useSettingsStore } from '@/core/stores/settings'
import { bootstrapApp } from './bootstrap'
import { installEmbedChannel } from './composables/useEmbedChannel'
import type { DefenseAssistantOptions } from './types'

export class DefenseAssistant {
  private app: App
  private mountEl: HTMLElement

  constructor(options: DefenseAssistantOptions = {}) {
    const mountTarget =
      typeof options.mount === 'string'
        ? (document.querySelector(options.mount) as HTMLElement | null) || document.body
        : options.mount || document.body

    // 创建独立容器
    this.mountEl = document.createElement('div')
    this.mountEl.className = 'ba-v3-root'
    mountTarget.appendChild(this.mountEl)

    const opts = options

    // 初始化 Vue app（不挂到 #app，而是挂到独立容器）
    this.app = createApp({
      setup() {
        // 统一装配序（见 bootstrap.ts::bootstrapApp 注释）：配置应用 → auth-context →
        // 增强通知 → 会话 watcher → embed 注入（品牌色 / token）→ refresh 续期
        bootstrapApp({
          apiUrl: opts.apiUrl,
          tenant: opts.tenant,
          primaryColor: opts.primaryColor,
          token: opts.token,
        })

        // 安装 postMessage 通道（embed 模式核心）
        installEmbedChannel()

        // 同时渲染 FAB + Panel；Panel 由 store.panelOpen 控制显隐
        return () => h('div', { class: 'ba-v3-root-inner' }, [h(Fab), h(Panel)])
      },
    })

    this.app.use(createPinia())
    this.app.use(ElementPlus, { locale: zhCn })
    this.app.mount(this.mountEl)
  }

  /** 编程式打开/关闭面板 */
  open() {
    useSettingsStore().setPanelOpen(true)
  }

  close() {
    useSettingsStore().setPanelOpen(false)
  }

  /** 销毁实例 */
  destroy() {
    this.app.unmount()
    this.mountEl.remove()
  }
}
