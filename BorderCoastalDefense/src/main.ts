import { createApp } from 'vue'
import ElementPlus from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import 'element-plus/dist/index.css'
import './styles/theme.css'
import App from './App.vue'

// 助手 SDK mount 容器：动态创建并挂到 body 直系。
// 必须保证：① body 直系（不在任何带 transform/filter/perspective 的布局容器内，
// 否则 SDK FAB 的 position:fixed 定位基准被劫持）；② 在 new DefenseAssistant 之前已存在
// （loader.ts 以 '#assistant-root' 选择器传入 mount）。
const assistantRoot = document.createElement('div')
assistantRoot.id = 'assistant-root'
document.body.appendChild(assistantRoot)

const app = createApp(App)
app.use(ElementPlus, { locale: zhCn })
app.mount('#app')
