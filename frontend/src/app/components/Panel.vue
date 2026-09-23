<template>
  <div
    ref="panelRef"
    class="ba-v3-panel"
    :class="{ show: isVisible }"
    :style="panelStyle"
    role="dialog"
    aria-label="边海防智能助手"
  >
    <!-- 8 方向缩放手柄 -->
    <div
      v-for="dir in RESIZE_DIRS"
      :key="dir"
      :class="['ba-v3-resize-handle', `ba-v3-resize-${dir}`]"
      @mousedown.stop.prevent="onResizeStart($event, dir)"
    ></div>

    <!-- 头部（可拖动；最大化时禁用） -->
    <header
      class="ba-v3-header"
      :class="{ 'ba-v3-header-maximized': isMaximized }"
      @mousedown.stop.prevent="onDragStart"
    >
      <div class="ba-v3-title">边海防智能助手</div>
      <div class="ba-v3-header-actions">
        <HistorySearchToggle />
        <WorkspaceToggle />
        <MessagesToggle />
        <SettingsToggle />
        <button
          class="ba-v3-btn-icon"
          title="最大化"
          aria-label="最大化"
          :aria-pressed="isMaximized"
          @click="ui.toggleMaximize"
        >
          <!-- 最大化：方框+两个顶角线 -->
          <svg
            v-if="!isMaximized"
            class="ba-v3-icon"
            viewBox="0 0 24 24"
            aria-hidden="true"
            focusable="false"
          >
            <path d="M8 3H5a2 2 0 0 0-2 2v3" />
            <path d="M21 8V5a2 2 0 0 0-2-2h-3" />
            <path d="M3 16v3a2 2 0 0 0 2 2h3" />
            <path d="M16 21h3a2 2 0 0 0 2-2v-3" />
          </svg>
          <!-- 还原：两个重叠方框 -->
          <svg
            v-else
            class="ba-v3-icon"
            viewBox="0 0 24 24"
            aria-hidden="true"
            focusable="false"
          >
            <path d="M8 3H5a2 2 0 0 0-2 2v3" />
            <path d="M21 8V5a2 2 0 0 0-2-2h-3" />
            <path d="M3 16v3a2 2 0 0 0 2 2h3" />
            <path d="M16 21h3a2 2 0 0 0 2-2v-3" />
            <rect x="8" y="8" width="8" height="8" rx="1" />
          </svg>
        </button>
        <button
          v-if="!standalone"
          class="ba-v3-btn-icon"
          title="最小化"
          aria-label="最小化"
          @click="settings.setPanelOpen(false)"
        >
          <svg class="ba-v3-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
            <line x1="5" x2="19" y1="12" y2="12" />
          </svg>
        </button>
      </div>
    </header>

    <!-- 主体：侧边栏 + 消息区 -->
    <div class="ba-v3-body">
      <aside
        id="ba-v3-sidebar"
        class="ba-v3-sidebar"
        :class="{ collapsed: sidebarCollapsed, 'no-anim': isSidebarDragging }"
      >
        <Sidebar />
      </aside>

      <!-- 侧边栏切换把手：悬浮在 sidebar/main 边界上，half-on / half-off -->
      <!-- 鼠标按住水平拖动调整 sidebar 宽度；短按（未达阈值）仍触发折叠/展开 -->
      <!-- 注意：故意不绑定 @click —— 用 mousedown+mouseup 自行判断 click 语义，
           彻底规避浏览器原生 click 与拖动后 mouseup 的时序竞争（见 onSidebarDragEnd） -->
      <button
        type="button"
        class="ba-v3-sidebar-toggle"
        :class="{ collapsed: sidebarCollapsed, 'no-anim': isSidebarDragging }"
        :title="sidebarCollapsed ? '展开功能面板' : '收起功能面板'"
        :aria-label="sidebarCollapsed ? '展开功能面板' : '收起功能面板'"
        :aria-expanded="!sidebarCollapsed"
        aria-controls="ba-v3-sidebar"
        aria-keyshortcuts="ArrowLeft ArrowRight"
        @mousedown="onSidebarToggleMouseDown"
        @keydown="onSidebarToggleKeydown"
      >
        <svg class="ba-v3-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
          <rect x="3" y="3" width="18" height="18" rx="2" />
          <path d="M9 3v18" />
        </svg>
      </button>

      <main class="ba-v3-main" :class="{ full: sidebarCollapsed }">
        <KeepAlive>
          <component :is="currentView" v-bind="currentViewProps" />
        </KeepAlive>
      </main>

      <!-- 文档解析和上传弹层：挂在 .ba-v3-body 内（position:relative），
           overlay 的 inset:0 自动以 body 为定位上下文，避开 header 遮挡；
           body 包含 sidebar + main，弹层仍覆盖整个聊天区域 -->
      <DocumentDialog />

      <!-- 工作空间文档预览弹层：与 DocumentDialog 同位置 / 同样式（深色 v3 风） -->
      <FilePreview
        :open="workspace.previewOpen"
        :documents="workspace.documents"
        :current-index="workspace.previewIndex"
        @close="workspace.closePreview"
        @next="workspace.nextPreview"
        @prev="workspace.prevPreview"
      />
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, onMounted, onBeforeUnmount, watch } from 'vue'
import Sidebar from './Sidebar.vue'
import ChatView from '@/modules/chat/components/ChatView.vue'
import HistorySearchPanel from '@/modules/chat/history/components/HistorySearchPanel.vue'
import WorkspacePanel from '@/modules/knowledge/workspace/components/WorkspacePanel.vue'
import HistorySearchToggle from '@/modules/chat/history/components/HistorySearchToggle.vue'
import WorkspaceToggle from '@/modules/knowledge/workspace/components/WorkspaceToggle.vue'
import { MessagesToggle } from '@/modules/notifications'
import { SettingsToggle } from '@/modules/settings'
import { MessagesPanel } from '@/modules/notifications'
import { SettingsPanel } from '@/modules/settings'
import DocumentDialog from '@/modules/knowledge/document/components/DocumentDialog.vue'
import FilePreview from '@/modules/knowledge/workspace/components/FilePreview.vue'
import { registerShortcut, setActiveRoot } from '@/core/keyboard/registry'
import { useSettingsStore } from '@/core/stores/settings'
import { useUiStore, type ActiveView } from '@/core/stores/ui'
import { useWorkspaceStore } from '@/modules/knowledge/workspace/store'
import { useDocumentDialogStore } from '@/modules/knowledge/document/store'
import { useAuthStore } from '@/modules/auth/store'
import { useNotificationsStore } from '@/modules/notifications/store'
import { useChatStore } from '@/modules/chat/store'

const props = defineProps<{ standalone?: boolean }>()

const settings = useSettingsStore()
const ui = useUiStore()
const workspace = useWorkspaceStore()
// app 壳接线：chat 域 InputBar 经 props 回调打开 document 子模块解析弹窗（跨树走胶水）
const documentDialog = useDocumentDialogStore()
const auth = useAuthStore()
const notifications = useNotificationsStore()
const chat = useChatStore()

// 当前 main 区域视图：chat / search / workspace / messages / settings
// 动态组件 + KeepAlive 保留 chat 状态（MessageList 滚动位置 / SSE 流 / InputBar 草稿）
const currentView = computed(() => {
  switch (ui.activeView) {
    case 'search': return HistorySearchPanel
    case 'workspace': return WorkspacePanel
    case 'messages': return MessagesPanel
    case 'settings': return SettingsPanel
    default: return ChatView
  }
})

// 动态组件 props 注入：chat 视图接 onOpenParser；workspace 视图下传企业用量
// 开关（ModelsPanel「个人/企业」切换；scope 在 applyTokens 即可用）
const currentViewProps = computed<Record<string, unknown>>(() => {
  if (currentView.value === ChatView) {
    return { onOpenParser: () => documentDialog.openDialog('parse') }
  }
  if (currentView.value === WorkspacePanel) {
    return {
      enterpriseUsage: {
        enabled: auth.scopes.includes('usage:enterprise'),
        enterpriseId: auth.enterprise?.id ?? 0,
      },
    }
  }
  return {}
})

// standalone 模式：永远显示；embed 模式：由 store.panelOpen 控制
const isVisible = computed(() => props.standalone || settings.panelOpen)

// ===== 键盘控制（core/keyboard registry 接入）=====
// 根容器 ref：注册为焦点归属根（embed 模式宿主页按键不误触助手快捷键）
const panelRef = ref<HTMLElement | null>(null)
const shortcutDisposers: Array<() => void> = []

// 侧边栏折叠状态：真相源在 core ui store（需求二十三下沉——main agent 经
// chat store 的 ui_action 消费链可跨树驱动折叠；几何无关的纯状态）
const sidebarCollapsed = computed(() => ui.sidebarCollapsed)

// ===== 最大化 / 还原 =====
// 状态真相源同在 core ui store（panelMaximized）；本组件只保留几何副作用
// （保存/恢复 geometry + 撑满视口），由下方 watch 驱动
interface SavedGeometry { left: string; top: string; width: string; height: string }
const isMaximized = computed(() => ui.panelMaximized)
const savedGeometry = ref<SavedGeometry | null>(null)

// 最大化：保存当前 geometry 后撑满视口；还原：从快照恢复。
// 最大化状态：禁用拖动 + 缩放，圆角阴影去掉，ESC 退出
watch(() => ui.panelMaximized, (maximized) => {
  if (maximized) {
    // 未初始化（store 被外部驱动、panel 尚无 left/top）时先落位，快照才有据可还原
    initPosition()
    savedGeometry.value = {
      left: panelStyle.left,
      top: panelStyle.top,
      width: panelStyle.width,
      height: panelStyle.height,
    }
    panelStyle.left = '0px'
    panelStyle.top = '0px'
    panelStyle.width = `${window.innerWidth}px`
    panelStyle.height = `${window.innerHeight}px`
  } else if (savedGeometry.value) {
    panelStyle.left = savedGeometry.value.left
    panelStyle.top = savedGeometry.value.top
    panelStyle.width = savedGeometry.value.width
    panelStyle.height = savedGeometry.value.height
  }
})

// ESC 链（注册为 panel 级快捷键，allowInInput：Esc 无论焦点在哪都生效）：
// 1. 消息编辑态 textarea → 让权（其本地 @keydown.esc 取消编辑）
// 2. sidebar 拖动中 → 还原拖动前宽度
// 3. 最大化时 → 还原
// 4. EP 弹层（ElMessageBox / el-dialog 挂 body 顶层，不进 registry）让权
// 5. 非 chat 视图 → 切回 chat
// 自建弹层（DocumentDialog / FilePreview）注册 overlay/modal 级
// Esc，优先级天然压过本链，无需在此让权
// 返回 false = registry 让权放行（capture 命中但不吃掉事件）
function onEscape(): void | false {
  // 消息编辑 textarea 内按 Esc：事件放行给其本地 keydown 处理（取消编辑）
  const t = document.activeElement
  if (t instanceof HTMLElement && t.closest('textarea.ba-v3-message-edit-input')) {
    return false
  }
  // sidebar 拖动中按 ESC：还原到拖动前宽度
  if (sidebarDragState?.moved) {
    applySidebarWidth(sidebarDragState.startWidth)
    sidebarDragState = null
    document.removeEventListener('mousemove', onSidebarDragMove)
    document.removeEventListener('mouseup', onSidebarDragEnd)
    document.body.style.cursor = ''
    document.body.style.userSelect = ''
    isSidebarDragging.value = false
    return
  }
  if (isMaximized.value) {
    ui.toggleMaximize()
    return
  }
  if (document.querySelector('.el-overlay-message-box, .el-dialog')) {
    // EP 弹层开着：事件交还 EP 自身的 Esc 关闭（焦点/挂起守卫通常已拦住本链，
    // 此处是焦点异常留在 Panel 内时的兜底让权）
    return false
  }
  if (ui.activeView !== 'chat') {
    ui.setView('chat')
  }
}

// 快捷键注册表（onMounted 注册 / onBeforeUnmount 注销，disposers 统一收口）
function registerPanelShortcuts() {
  shortcutDisposers.push(
    registerShortcut({
      id: 'panel.toggle-sidebar',
      combo: 'mod+b',
      kind: 'panel',
      description: '折叠/展开侧边栏',
      allowInInput: true,
      handler: () => ui.toggleSidebar(),
    }),
    registerShortcut({
      id: 'panel.esc-chain',
      combo: 'escape',
      kind: 'panel',
      allowInInput: true,
      handler: onEscape,
    }),
    registerShortcut({
      id: 'panel.help',
      combo: '?',
      kind: 'panel',
      description: '打开设置-键盘快捷键',
      // 快捷键说明已迁入设置面板 tab；经 core ui store 中转（跨树，见 openSettingsWithTab）
      handler: () => ui.openSettingsWithTab('shortcuts'),
    }),
    registerShortcut({
      id: 'panel.focus-search',
      combo: 'ctrl+f',
      kind: 'panel',
      description: '打开历史搜索',
      allowInInput: true,
      handler: () => ui.setView('search'),
    }),
  )

  // Ctrl+1..5 视图切换
  const viewKeys: Array<[digit: string, view: ActiveView, label: string]> = [
    ['1', 'chat', '对话'],
    ['2', 'search', '历史搜索'],
    ['3', 'workspace', '知识库'],
    ['4', 'messages', '消息中心'],
    ['5', 'settings', '设置'],
  ]
  for (const [digit, view, label] of viewKeys) {
    shortcutDisposers.push(
      registerShortcut({
        id: `panel.view-${view}`,
        combo: `ctrl+${digit}`,
        kind: 'panel',
        description: `切换到${label}`,
        allowInInput: true,
        handler: () => ui.setView(view),
      }),
    )
  }
}

// ===== 拖动 + 缩放 =====
type ResizeDir = 'n' | 's' | 'e' | 'w' | 'ne' | 'nw' | 'se' | 'sw'
const RESIZE_DIRS: ResizeDir[] = ['n', 's', 'e', 'w', 'ne', 'nw', 'se', 'sw']

const MIN_W = 360
const MIN_H = 420
const EDGE_OFFSET = 28 // 距离右下角

// 从 :root 读取 CSS 变量（让 tokens.scss 的 --ba-width / --ba-height 修改生效）
function readInitSize(): { w: number; h: number } {
  if (typeof window === 'undefined') return { w: 440, h: 640 }
  const root = getComputedStyle(document.documentElement)
  const w = parseInt(root.getPropertyValue('--ba-width').trim()) || 440
  const h = parseInt(root.getPropertyValue('--ba-height').trim()) || 640
  return { w, h }
}

// panel 几何状态：用 left/top 定位（可被拖动改写）
const panelStyle = reactive<{
  left: string
  top: string
  width: string
  height: string
  right: string
  bottom: string
}>({
  left: 'auto',
  top: 'auto',
  width: 'var(--ba-width)',
  height: 'var(--ba-height)',
  right: `${EDGE_OFFSET}px`,
  bottom: `${EDGE_OFFSET}px`,
})

let initialized = false
function initPosition() {
  if (initialized) return
  initialized = true
  const { w, h } = readInitSize()
  const ww = window.innerWidth
  const wh = window.innerHeight
  panelStyle.right = 'auto'
  panelStyle.bottom = 'auto'
  panelStyle.width = `${w}px`
  panelStyle.height = `${h}px`
  panelStyle.left = `${Math.max(EDGE_OFFSET, ww - w - EDGE_OFFSET)}px`
  panelStyle.top = `${Math.max(EDGE_OFFSET, wh - h - EDGE_OFFSET)}px`
}

onMounted(() => {
  // 提前算好坐标，避免首次显示时跳变
  initPosition()
  // 恢复用户上次调整的 sidebar 宽度（settings 已做范围校验）
  if (settings.sidebarWidth != null) {
    applySidebarWidth(settings.sidebarWidth)
  }
  window.addEventListener('resize', onWindowResize)
  // 键盘调度接入：焦点归属根 + 面板级快捷键（SPA/embed 同路径）
  setActiveRoot(panelRef.value)
  registerPanelShortcuts()

  // 通知 SSE 生命周期：登录态变化时 connect / disconnect
  // immediate=true 让初始已登录（如 embed 注入 token）立即触发
  watch(
    () => auth.isAuthed,
    (ok) => {
      if (ok) {
        // 等下一帧让 accessToken 完全写入再连
        notifications.connect()
      } else {
        notifications.disconnect()
        // 登出联动：语音会话依赖登录态 token，立即终止（幂等）
        chat.stopVoiceSession()
      }
    },
    { immediate: true },
  )
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', onWindowResize)
  // 注销本面板注册的全部快捷键与焦点根（embed destroy 路径同样触达）
  for (const dispose of shortcutDisposers) dispose()
  shortcutDisposers.length = 0
  setActiveRoot(null)
  cleanupDrag()
  cleanupResize()
  // 释放 SSE 长连接
  notifications.disconnect()
})

function onWindowResize() {
  if (!initialized) return
  // 最大化状态：跟随视口尺寸
  if (isMaximized.value) {
    panelStyle.width = `${window.innerWidth}px`
    panelStyle.height = `${window.innerHeight}px`
    return
  }
  const curLeft = parseFloat(panelStyle.left)
  const curTop = parseFloat(panelStyle.top)
  const curW = parseFloat(panelStyle.width)
  const curH = parseFloat(panelStyle.height)
  const maxLeft = window.innerWidth - 100
  const maxTop = window.innerHeight - 50
  panelStyle.left = `${Math.min(curLeft, maxLeft)}px`
  panelStyle.top = `${Math.min(curTop, maxTop)}px`
  // 不主动缩回尺寸；超出右下角的让用户自己处理
  void curW
  void curH
  // sidebar 宽度可能因 panel 缩放超出新的合法范围 → clamp
  clampSidebarWidth()
}

// --- 拖动 ---
interface DragState {
  startX: number
  startY: number
  startLeft: number
  startTop: number
}
let dragState: DragState | null = null

function onDragStart(e: MouseEvent) {
  if (e.button !== 0) return
  // 最大化状态不允许拖动（撑满视口，无意义）
  if (isMaximized.value) return
  // 点中按钮则不拖动
  if ((e.target as HTMLElement).closest('button')) return
  initPosition()
  dragState = {
    startX: e.clientX,
    startY: e.clientY,
    startLeft: parseFloat(panelStyle.left),
    startTop: parseFloat(panelStyle.top),
  }
  document.addEventListener('mousemove', onDragMove)
  document.addEventListener('mouseup', onDragEnd)
  document.body.style.userSelect = 'none'
}

function onDragMove(e: MouseEvent) {
  if (!dragState) return
  const dx = e.clientX - dragState.startX
  const dy = e.clientY - dragState.startY
  const w = parseFloat(panelStyle.width)
  // 至少保留 80px 在视口内
  const minVisible = 80
  const left = Math.max(-(w - minVisible), Math.min(window.innerWidth - minVisible, dragState.startLeft + dx))
  const top = Math.max(0, Math.min(window.innerHeight - 40, dragState.startTop + dy))
  panelStyle.left = `${left}px`
  panelStyle.top = `${top}px`
}

function onDragEnd() {
  dragState = null
  cleanupDrag()
}

function cleanupDrag() {
  document.removeEventListener('mousemove', onDragMove)
  document.removeEventListener('mouseup', onDragEnd)
  document.body.style.userSelect = ''
}

// --- 缩放 ---
interface ResizeState {
  dir: ResizeDir
  startX: number
  startY: number
  startLeft: number
  startTop: number
  startWidth: number
  startHeight: number
}
let resizeState: ResizeState | null = null

function onResizeStart(e: MouseEvent, dir: ResizeDir) {
  if (e.button !== 0) return
  // 最大化状态不允许缩放（撑满视口，无意义）
  if (isMaximized.value) return
  initPosition()
  resizeState = {
    dir,
    startX: e.clientX,
    startY: e.clientY,
    startLeft: parseFloat(panelStyle.left),
    startTop: parseFloat(panelStyle.top),
    startWidth: parseFloat(panelStyle.width),
    startHeight: parseFloat(panelStyle.height),
  }
  document.addEventListener('mousemove', onResizeMove)
  document.addEventListener('mouseup', onResizeEnd)
  document.body.style.userSelect = 'none'
}

function onResizeMove(e: MouseEvent) {
  if (!resizeState) return
  const { dir, startX, startY, startLeft, startTop, startWidth, startHeight } = resizeState
  const dx = e.clientX - startX
  const dy = e.clientY - startY

  let left = startLeft
  let top = startTop
  let width = startWidth
  let height = startHeight

  if (dir.includes('e')) {
    width = Math.max(MIN_W, startWidth + dx)
  }
  if (dir.includes('s')) {
    height = Math.max(MIN_H, startHeight + dy)
  }
  if (dir.includes('w')) {
    const newW = Math.max(MIN_W, startWidth - dx)
    left = startLeft + (startWidth - newW)
    width = newW
  }
  if (dir.includes('n')) {
    const newH = Math.max(MIN_H, startHeight - dy)
    top = startTop + (startHeight - newH)
    height = newH
  }

  panelStyle.left = `${left}px`
  panelStyle.top = `${top}px`
  panelStyle.width = `${width}px`
  panelStyle.height = `${height}px`
}

function onResizeEnd() {
  resizeState = null
  cleanupResize()
  clampSidebarWidth()
}

function cleanupResize() {
  document.removeEventListener('mousemove', onResizeMove)
  document.removeEventListener('mouseup', onResizeEnd)
  document.body.style.userSelect = ''
}

// ===== sidebar 宽度拖动（按住 toggle 按钮水平拖动）=====
// click vs drag：mousedown 记录 startX；mousemove 水平位移 ≥ 阈值 → 进入 drag；
// mouseup 时若未进入 drag → 触发原 click（toggleSidebar）
const SIDEBAR_MIN = 140
const MIN_MAIN_W = 360
const SIDEBAR_DRAG_THRESHOLD = 4 // px
const SIDEBAR_KEYBOARD_STEP = 20 // 键盘单次调宽步长

interface SidebarDragState {
  startX: number
  startWidth: number       // mousedown 时 --ba-sidebar-w 的值（折叠态仍保留）
  startCollapsed: boolean  // mousedown 时 sidebarCollapsed 的值
  moved: boolean
}
let sidebarDragState: SidebarDragState | null = null
// 拖动期间临时禁用 sidebar/toggle 的 CSS transition（否则每次 mousemove 都触发 250ms 过渡 → 视觉延迟）
const isSidebarDragging = ref(false)

function sidebarMaxWidth(): number {
  const panelW = parseFloat(panelStyle.width)
  if (!Number.isFinite(panelW)) return SIDEBAR_MIN
  return Math.max(SIDEBAR_MIN, Math.floor(panelW - MIN_MAIN_W))
}

function applySidebarWidth(w: number) {
  if (!Number.isFinite(w)) return
  document.documentElement.style.setProperty('--ba-sidebar-w', `${w}px`)
}

function readCurrentSidebarWidth(): number {
  const raw = getComputedStyle(document.documentElement).getPropertyValue('--ba-sidebar-w')
  const v = parseFloat(raw)
  return Number.isFinite(v) && v > 0 ? v : 190
}

function onSidebarToggleMouseDown(e: MouseEvent) {
  if (e.button !== 0) return            // 仅左键
  // 不再因 sidebarCollapsed return：折叠态下 mousedown 也注册监听，
  // mousemove 首次达阈值时先展开再继续拖（UX 与 VS Code/IntelliJ 一致）
  // 最大化状态下也允许拖动（不变 panel 几何，仅动内部 sidebar）
  e.preventDefault()                    // 阻止默认文字选区
  sidebarDragState = {
    startX: e.clientX,
    startWidth: readCurrentSidebarWidth(),
    startCollapsed: sidebarCollapsed.value,
    moved: false,
  }
  document.addEventListener('mousemove', onSidebarDragMove)
  document.addEventListener('mouseup', onSidebarDragEnd)
}

function onSidebarDragMove(e: MouseEvent) {
  if (!sidebarDragState) return
  const dx = e.clientX - sidebarDragState.startX
  if (!sidebarDragState.moved) {
    if (Math.abs(dx) < SIDEBAR_DRAG_THRESHOLD) return
    sidebarDragState.moved = true
    // 折叠态首次进入 drag：先展开（.collapsed width:0 → var(--ba-sidebar-w)），
    // 让 sidebar 从折叠态平滑过渡到拖动态
    if (sidebarCollapsed.value) {
      ui.setSidebarCollapsed(false)
    }
    // 禁用 transition：拖动期间 sidebar width 和 toggle left 需要瞬时跟随光标
    isSidebarDragging.value = true
    document.body.style.cursor = 'ew-resize'
    document.body.style.userSelect = 'none'
  }
  const max = sidebarMaxWidth()
  const newW = Math.max(SIDEBAR_MIN, Math.min(max, sidebarDragState.startWidth + dx))
  applySidebarWidth(newW)
}

function onSidebarDragEnd() {
  const st = sidebarDragState
  document.removeEventListener('mousemove', onSidebarDragMove)
  document.removeEventListener('mouseup', onSidebarDragEnd)
  document.body.style.cursor = ''
  document.body.style.userSelect = ''
  isSidebarDragging.value = false
  sidebarDragState = null
  if (!st) return
  if (st.moved) {
    // 真正拖动：持久化最终宽度（setSidebarWidth 内部带范围校验）
    settings.setSidebarWidth(readCurrentSidebarWidth())
  } else {
    // 未进入 drag：视为 click，触发折叠/展开切换
    // （故意不依赖浏览器原生 click —— mouseup→click 时序与 setTimeout race 不可控，
    // 自己模拟保证 100% 可预测）
    ui.toggleSidebar()
  }
}

// 键盘调宽：←/→ 每次 ±20px（clamp 到 [SIDEBAR_MIN, sidebarMaxWidth]），松手即持久化
// （与鼠标拖动等价：折叠态按 → 先展开再调宽，键盘用户无需鼠标）
function onSidebarToggleKeydown(e: KeyboardEvent) {
  if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return
  e.preventDefault()
  if (e.key === 'ArrowRight' && sidebarCollapsed.value) {
    ui.setSidebarCollapsed(false)
  }
  const delta = e.key === 'ArrowLeft' ? -SIDEBAR_KEYBOARD_STEP : SIDEBAR_KEYBOARD_STEP
  const cur = readCurrentSidebarWidth()
  const clamped = Math.max(SIDEBAR_MIN, Math.min(sidebarMaxWidth(), cur + delta))
  applySidebarWidth(clamped)
  settings.setSidebarWidth(clamped)
}

// panel resize / 窗口 resize 后 clamp sidebar 到合法范围（main 至少 MIN_MAIN_W）
function clampSidebarWidth() {
  const cur = readCurrentSidebarWidth()
  const max = sidebarMaxWidth()
  const clamped = Math.max(SIDEBAR_MIN, Math.min(max, cur))
  if (Math.abs(clamped - cur) >= 1) {
    applySidebarWidth(clamped)
    settings.setSidebarWidth(clamped)
  }
}
</script>

<style scoped lang="scss">
// 严格平移 v3 .ba-v3-panel 样式
.ba-v3-panel {
  position: fixed;
  width: var(--ba-width);
  height: var(--ba-height);
  // 根容器底走 page-bg（内容区背景），与 sidebar 组解耦：改侧边栏背景不再影响 main 区域
  background: var(--ba-page-bg);
  border-radius: var(--ba-radius-lg);
  box-shadow: var(--ba-shadow-md);
  z-index: 99998;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  // 外框描边归全局 card 组（面板是全局功能件）；侧边栏内边框走 sidebar 组（L724）
  border: 1px solid var(--ba-card-border);
  transform: scale(0.92) translateY(20px);
  opacity: 0;
  pointer-events: none;
  transition: transform 0.3s var(--ba-transition), opacity 0.3s var(--ba-transition);
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
  font-size: 15px;
  // 根字色沿用 sidebar-text（聊天内容区文字归 messages.asst_text，见 ChatView）
  color: var(--ba-sidebar-text);
}

// 顶部彩虹线
.ba-v3-panel::before {
  content: '';
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
  height: 2px;
  background: linear-gradient(90deg, transparent, var(--ba-header-logo), var(--ba-header-logo-accent), transparent);
  z-index: 10;
  pointer-events: none;
}

.ba-v3-panel.show {
  transform: scale(1) translateY(0);
  opacity: 1;
  pointer-events: all;
}

// 头部
.ba-v3-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 18px;
  background: var(--ba-header-bg);
  border-bottom: 1px solid var(--ba-header-border);
  flex-shrink: 0;
  position: relative;
  cursor: move; // 拖动光标
  // 高于 .ba-v3-doc-overlay(200)：文档弹层打开时 header 仍可拖动 + 按钮可点
  // 对齐 VS Code / Figma / IntelliJ：弹窗打开时窗口标题栏始终可见可操作
  z-index: 250;
}

.ba-v3-header-actions {
  cursor: default; // 按钮区不显示拖动光标
}

.ba-v3-title {
  font-weight: 600;
  font-size: var(--ba-font-lg);
  color: var(--ba-header-text);
  letter-spacing: 0.3px;
}

.ba-v3-header-actions {
  display: flex;
  gap: 4px;
}

.ba-v3-btn-icon {
  background: none;
  border: none;
  // 顶栏功能按钮（最大化/最小化）图标走 header.icon 专项，不随全局按钮组联动
  color: var(--ba-header-icon);
  cursor: pointer;
  padding: 6px;
  border-radius: var(--ba-radius-sm);
  display: flex;
  align-items: center;
  justify-content: center;
  transition: background 0.2s, color 0.2s;
}

.ba-v3-btn-icon:hover {
  background: var(--ba-header-icon-hover-bg);
  color: var(--ba-header-icon-hover);
}

.ba-v3-btn-icon:focus-visible {
  outline: 2px solid var(--ba-header-icon-hover);
  outline-offset: 2px;
}

// SVG 图标通用样式（与 InputBar 一致：lucide-style 线条矢量）
.ba-v3-icon {
  width: 16px;
  height: 16px;
  fill: none;
  stroke: currentColor;
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
  flex-shrink: 0;
  display: block;
}

// 最大化时：头部拖动光标降级为 default；panel 去圆角阴影贴近视口边缘
.ba-v3-header-maximized {
  cursor: default;
}

.ba-v3-panel:has(.ba-v3-header-maximized) {
  border-radius: 0;
  border-color: transparent;
}

// 最大化时隐藏 8 方向缩放手柄
.ba-v3-panel:has(.ba-v3-header-maximized) .ba-v3-resize-handle {
  display: none;
}

// 主体
.ba-v3-body {
  display: flex;
  flex: 1;
  overflow: hidden;
  position: relative;
}

.ba-v3-sidebar {
  width: var(--ba-sidebar-w);
  background: var(--ba-sidebar-bg);
  border-right: 1px solid var(--ba-sidebar-border);
  overflow-y: auto;
  flex-shrink: 0;
  transition: width 0.25s var(--ba-transition), border-color 0.25s;
}

.ba-v3-sidebar.collapsed {
  width: 0;
  border-right-color: transparent;
}

// 拖动期间禁用过渡（避免每次 mousemove 触发 250ms width 动画 → 视觉延迟）
.ba-v3-sidebar.no-anim,
.ba-v3-sidebar-toggle.no-anim {
  transition: none !important;
}

.ba-v3-main {
  flex: 1;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  min-width: 0;
  position: relative; // HistorySearch overlay (Teleport) 的定位基准
}

.ba-v3-messages {
  flex: 1;
  overflow-y: auto;
  padding: 16px 18px;
  display: flex;
  flex-direction: column;
  gap: 14px;
  scroll-behavior: smooth;
}

// ===== 8 方向缩放手柄 =====
// 四条边：6px 厚，避开角落 12px
// z-index: 60 高于 HistorySearch/Workspace overlay 的 z-index:50（这两个 overlay
// 通过 Teleport 挂到 .ba-v3-main，与 panel 边缘手柄的可见像素区重叠，
// 必须保证手柄在最上层才能正确接收 mousedown 与显示 resize cursor）
.ba-v3-resize-handle {
  position: absolute;
  z-index: 260; // 高于 .ba-v3-doc-overlay(200)，文档弹层打开时仍可 8 方向拉伸
}
.ba-v3-resize-n  { top: -3px;    left: 12px;   right: 12px;  height: 6px;  cursor: n-resize; }
.ba-v3-resize-s  { bottom: -3px; left: 12px;   right: 12px;  height: 6px;  cursor: s-resize; }
.ba-v3-resize-e  { right: -3px;  top: 12px;    bottom: 12px; width: 6px;   cursor: e-resize; }
.ba-v3-resize-w  { left: -3px;   top: 12px;    bottom: 12px; width: 6px;   cursor: w-resize; }
// 四个角：12x12，z-index 更高（覆盖边 + 高于 overlay 200）
.ba-v3-resize-ne { top: -3px;    right: -3px;  width: 12px;  height: 12px; cursor: ne-resize; z-index: 261; }
.ba-v3-resize-nw { top: -3px;    left: -3px;   width: 12px;  height: 12px; cursor: nw-resize; z-index: 261; }
.ba-v3-resize-se { bottom: -3px; right: -3px;  width: 12px;  height: 12px; cursor: se-resize; z-index: 261; }
.ba-v3-resize-sw { bottom: -3px; left: -3px;   width: 12px;  height: 12px; cursor: sw-resize; z-index: 261; }

// ===== sidebar/main 边界悬浮切换把手 =====
// 工业级把手设计：圆形按钮 half-on sidebar / half-on main，紧贴所控对象
.ba-v3-sidebar-toggle {
  position: absolute;
  // left = sidebar 宽度：按钮自动跟随 sidebar 宽度变化（CSS 变量驱动，无 JS 监听）
  left: var(--ba-sidebar-w, 190px);
  top: 50%;
  // 居中跨在边界上：强化"我控制这条边界"的视觉语义
  transform: translate(-50%, -50%);
  // 与 .ba-v3-sidebar 的 width 过渡同步（同一个 easing + 时长）
  transition: left 0.25s var(--ba-transition),
              background 0.2s, color 0.2s, box-shadow 0.2s;

  width: 24px;
  height: 24px;
  border-radius: var(--ba-radius-pill);
  // 折叠把手三态走 sidebar.fold_* 专项（独立于 messages/button/accent 组）
  background: var(--ba-sidebar-fold-bg);
  border: 1px solid var(--ba-sidebar-fold-border);
  box-shadow: var(--ba-shadow-sm);
  color: var(--ba-sidebar-muted);
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 0;
  z-index: 10; // 高于 sidebar/main 内容（默认 auto），低于 header

  &:hover {
    background: var(--ba-sidebar-fold-hover);
    // 字色按 fold_hover 亮度自动派生对比色（原复用 sidebar.active 与底同品牌色致图标消失）
    color: var(--ba-sidebar-fold-text);
    box-shadow: 0 4px 12px var(--ba-sidebar-fold-glow);
  }

  &:focus-visible {
    outline: 2px solid var(--ba-sidebar-fold-hover);
    outline-offset: 2px;
  }

  // 折叠状态：贴 panel 左缘（sidebar width:0 时按钮仍在视口内）
  &.collapsed {
    left: 12px;
  }

  // 按下时暗示可水平拖动（mousedown 后未达阈值时短暂可见）
  &:active {
    cursor: ew-resize;
  }

  // SVG 缩小适应 24px 圆按钮（默认 .ba-v3-icon 是 16px）
  .ba-v3-icon {
    width: 14px;
    height: 14px;
  }
}
</style>
