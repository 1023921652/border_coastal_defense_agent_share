<template>
  <div class="ba-v3-settings-panel">
    <!-- 顶部工具栏（与 MessagesPanel 同款） -->
    <div class="ba-v3-workspace-toolbar">
      <div class="ba-v3-workspace-toolbar-title">
        <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2">
          <path
            d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z"
          />
          <circle cx="12" cy="12" r="3" />
        </svg>
        <span>设置</span>
      </div>
      <button
        class="ba-v3-workspace-close"
        title="关闭（Esc）"
        aria-label="关闭"
        @click="ui.setView('chat')"
      >
        <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
          <line x1="18" y1="6" x2="6" y2="18" />
          <line x1="6" y1="6" x2="18" y2="18" />
        </svg>
      </button>
    </div>

    <!-- Tab 条（自定义 button，与 MessagesPanel 筛选条同款） -->
    <div class="ba-v3-settings-tabs">
      <button
        v-for="tab in TABS"
        :key="tab.key"
        :class="{ active: tab.key === activeTab, disabled: tab.disabled }"
        :disabled="tab.disabled"
        :title="tab.disabled ? '敬请期待' : tab.label"
        @click="!tab.disabled && (activeTab = tab.key)"
      >
        {{ tab.label }}
      </button>
    </div>

    <!-- 内容区 -->
    <div class="ba-v3-settings-content">
      <!-- 错误边界：子组件（ThemePanel / ShortcutsPanel）throw 时显示重试，避免整页空白 -->
      <div v-if="panelError" class="ba-v3-settings-error">
        <div>面板加载失败</div>
        <button class="ba-v3-settings-retry" @click="panelError = false">重试</button>
      </div>
      <ThemePanel v-else-if="activeTab === 'theme'" />
      <ShortcutsPanel v-else-if="activeTab === 'shortcuts'" />
      <div v-else class="ba-v3-settings-placeholder">敬请期待</div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onErrorCaptured, ref, watch } from 'vue'
import { useUiStore } from '@/core/stores/ui'
import ShortcutsPanel from '@/core/components/ShortcutsPanel.vue'
import ThemePanel from '@/modules/settings/theme/ThemePanel.vue'

const ui = useUiStore()

type SettingsTab = 'theme' | 'shortcuts' | 'account' | 'about'
interface TabDef {
  key: SettingsTab
  label: string
  disabled: boolean
}

const TABS: TabDef[] = [
  { key: 'theme', label: '界面主题', disabled: false },
  { key: 'shortcuts', label: '键盘快捷键', disabled: false },
  { key: 'account', label: '账号安全', disabled: true },
  { key: 'about', label: '关于', disabled: true },
]

const activeTab = ref<SettingsTab>('theme')
const panelError = ref(false)

// 消费 ui store 的待激活 tab（'?' 键 → openSettingsWithTab('shortcuts')）。
// watch 持续响应覆盖「设置已打开时按 ?」（KeepAlive 缓存下组件不重新 setup，
// 但 watch 存活）；immediate 覆盖「从其它视图按 ? 后组件才挂载」的时序。
// 白名单校验：core store 只存 string（不引 modules 类型），非法值回退 theme
const VALID_TABS: SettingsTab[] = TABS.map((t) => t.key)
watch(
  () => ui.pendingSettingsTab,
  (tab) => {
    if (tab == null) return
    ui.consumePendingSettingsTab()
    activeTab.value = VALID_TABS.includes(tab as SettingsTab) ? (tab as SettingsTab) : 'theme'
  },
  { immediate: true },
)

// 子组件（ThemePanel / ShortcutsPanel）setup / render throw 时兜底，避免整页空白
onErrorCaptured((err) => {
  console.error('[SettingsPanel] child threw:', err)
  panelError.value = true
  // 返 false 阻止错误继续向上冒泡（防 App.vue 全局 onErrorCaptured 把整页换 LoginView）
  return false
})
</script>

<style scoped lang="scss">
.ba-v3-settings-panel {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
}

.ba-v3-workspace-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 16px;
  border-bottom: 1px solid var(--ba-card-border);
}

.ba-v3-workspace-toolbar-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  color: var(--ba-card-text);
  font-weight: 500;

  svg {
    flex-shrink: 0;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
}

.ba-v3-workspace-close {
  flex-shrink: 0;
  width: 28px;
  height: 28px;
  padding: 0;
  background: transparent;
  border: none;
  border-radius: 6px;
  // 静止态归浅朴素级；hover 保持 danger 语义色
  color: var(--ba-button-plain-light-text, var(--ba-card-muted));
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  transition: background 0.15s, color 0.15s;

  svg {
    width: 14px;
    height: 14px;
    fill: none;
    stroke: currentColor;
    stroke-width: 2;
    stroke-linecap: round;
    stroke-linejoin: round;
  }

  &:hover {
    background: var(--ba-danger-dim);
    color: var(--ba-accent-danger);
  }

  &:focus-visible {
    outline: 2px solid var(--ba-accent-brand, #3b82f6);
    outline-offset: 2px;
  }
}

.ba-v3-settings-tabs {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 8px 12px;
  border-bottom: 1px solid var(--ba-card-border);

  button {
    // tab 归浅朴素级：透明底文字钮，hover 才显底；active 为选中态保持 plain 组
    background: transparent;
    border: 1px solid transparent;
    color: var(--ba-button-plain-light-text, var(--ba-card-muted));
    padding: 4px 12px;
    border-radius: 4px;
    font-size: 12px;
    cursor: pointer;
    transition: all 0.15s;

    &:hover:not(.disabled) {
      background: var(--ba-button-plain-light-bg-hover, var(--ba-card-hover-bg));
      color: var(--ba-button-plain-light-text-hover, var(--ba-card-text));
    }

    &.active {
      background: var(--ba-card-tag-bg);
      color: var(--ba-button-plain-text-hover, #ffffff);
      border-color: var(--ba-button-plain-border, transparent);
    }

    &.disabled,
    &:disabled {
      opacity: 0.4;
      cursor: not-allowed;
    }
  }
}

.ba-v3-settings-content {
  flex: 1;
  overflow-y: auto;
  min-height: 0;
}

.ba-v3-settings-placeholder {
  text-align: center;
  color: var(--ba-card-muted);
  font-size: 13px;
  padding: 60px 20px;
}

.ba-v3-settings-error {
  text-align: center;
  color: var(--ba-card-muted);
  font-size: 13px;
  padding: 60px 20px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
}

.ba-v3-settings-retry {
  padding: 4px 16px;
  background: transparent;
  border: 1px solid var(--ba-button-plain-border, var(--ba-card-border));
  color: var(--ba-button-plain-text, var(--ba-card-text));
  border-radius: 4px;
  cursor: pointer;
  font-size: 12px;

  &:hover {
    background: var(--ba-button-plain-bg-hover, var(--ba-card-hover-bg));
  }
}
</style>
