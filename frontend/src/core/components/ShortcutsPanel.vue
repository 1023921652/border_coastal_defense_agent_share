<template>
  <!-- 键盘快捷键列表（嵌入组件）：数据来自 core/keyboard registry（listShortcuts），
       由 SettingsPanel 的 shortcuts tab 挂载；不依赖任何 modules —— 架构规则⑤
       （core ✗ modules|app）保持成立。原 modal 形态（overlay + 焦点陷阱 + Esc
       注册）已随顶栏图标按钮移除，迁移为设置面板 tab 内容 -->
  <div class="ba-v3-shortcuts-panel" aria-label="键盘快捷键列表">
    <section v-for="g in groups" :key="g.kind" class="ba-v3-shortcuts-group">
      <ul class="ba-v3-shortcuts-list">
        <li v-for="s in g.items" :key="s.id" class="ba-v3-shortcuts-item">
          <kbd class="ba-v3-shortcuts-key">{{ prettyCombo(s.combo) }}</kbd>
          <span class="ba-v3-shortcuts-desc">{{ s.description }}</span>
        </li>
      </ul>
    </section>
    <p v-if="groups.length === 0" class="ba-v3-shortcuts-empty">当前无已注册的快捷键</p>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import {
  listShortcuts,
  isMacPlatform,
  type ScopeKind,
  type ShortcutInfo,
} from '@/core/keyboard'

const KIND_LABELS: Record<ScopeKind, string> = {
  global: '全局',
  panel: '面板',
  view: '视图',
  overlay: '弹层',
  modal: '对话框',
}

const groups = computed<Array<{ kind: ScopeKind; label: string; items: ShortcutInfo[] }>>(() => {
  // registry 读取异常时组件级自愈：降级空列表 + warn，不打断设置面板其它 tab
  // （外层 SettingsPanel 的 onErrorCaptured 是最后防线，能就地降级更好）
  try {
    const map = new Map<ScopeKind, ShortcutInfo[]>()
    for (const s of listShortcuts()) {
      const arr = map.get(s.kind) ?? []
      arr.push(s)
      map.set(s.kind, arr)
    }
    return Array.from(map.entries()).map(([kind, items]) => ({
      kind,
      label: KIND_LABELS[kind],
      items,
    }))
  } catch (err) {
    console.warn('[ShortcutsPanel] listShortcuts failed, fallback to empty:', err)
    return []
  }
})

/** 展示格式化：'ctrl+k' → 'Ctrl + K'；方向键/Escape 用短标签 */
function prettyCombo(combo: string): string {
  return combo
    .split('+')
    .map((raw) => {
      const p = raw.toLowerCase()
      switch (p) {
        case 'ctrl': case 'control': return 'Ctrl'
        case 'shift': return 'Shift'
        case 'alt': case 'option': return 'Alt'
        case 'meta': case 'cmd': case 'command': return 'Cmd'
        case 'mod': return isMacPlatform() ? 'Cmd' : 'Ctrl'
        case 'esc': case 'escape': return 'Esc'
        case 'arrowup': return '↑'
        case 'arrowdown': return '↓'
        case 'arrowleft': return '←'
        case 'arrowright': return '→'
        case 'enter': case 'return': return 'Enter'
        case ' ': case 'space': case 'spacebar': return 'Space'
        case 'backspace': return 'Backspace'
        default:
          return raw.length === 1 ? raw.toUpperCase() : raw.charAt(0).toUpperCase() + raw.slice(1)
      }
    })
    .join(' + ')
}
</script>

<style scoped lang="scss">
// 嵌入形态：外层是 SettingsPanel 的 .ba-v3-settings-content（flex:1 + overflow-y:auto），
// 本组件只负责内边距与列表样式，滚动交给外层容器
.ba-v3-shortcuts-panel {
  padding: 4px 18px 16px;
}

.ba-v3-shortcuts-group-title {
  margin: 12px 0 6px;
  font-size: var(--ba-font-sm);
  font-weight: 600;
  color: var(--ba-input-placeholder);
  text-transform: uppercase;
  letter-spacing: 0.5px;
}

.ba-v3-shortcuts-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.ba-v3-shortcuts-item {
  display: flex;
  align-items: center;
  gap: 12px;
}

.ba-v3-shortcuts-key {
  min-width: 72px;
  text-align: center;
  font-family: ui-monospace, 'Cascadia Code', Consolas, monospace;
  font-size: var(--ba-font-sm);
  color: var(--ba-dialog-text);
  background: var(--ba-button-plain-bg);
  border: 1px solid var(--ba-button-plain-border);
  border-bottom-width: 2px;
  border-radius: var(--ba-radius-sm);
  padding: 3px 8px;
  white-space: nowrap;
}

.ba-v3-shortcuts-desc {
  color: var(--ba-dialog-text);
  font-size: var(--ba-font-sm);
}

.ba-v3-shortcuts-empty {
  color: var(--ba-input-placeholder);
  font-size: var(--ba-font-sm);
  text-align: center;
  padding: 24px 0;
}
</style>
