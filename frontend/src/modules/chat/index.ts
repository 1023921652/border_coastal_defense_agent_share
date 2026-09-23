// chat 模块公共面（镜像 backend app/chat/__init__.py）
// app 装配层与其它消费方优先从这里 import；跨树禁止（见 core/architecture 测试）
export { useChatStore } from './store'
export { default as ChatView } from './components/ChatView.vue'
export * from './types'

// history 子模块公共面（父模块可组合自身子模块）
export { useSearchHistoryStore } from './history/store'
export { default as HistorySearchPanel } from './history/components/HistorySearchPanel.vue'
export { default as HistorySearchToggle } from './history/components/HistorySearchToggle.vue'
