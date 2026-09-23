<template>
  <div class="ba-v3-sc-panel">
    <!-- 配置说明（复刻 PreferencesPanel 提示条样式） -->
    <div class="ba-v3-sc-alert">
      <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor"
           stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <circle cx="12" cy="12" r="10" />
        <path d="M12 16v-4" />
        <path d="M12 8h.01" />
      </svg>
      <div class="ba-v3-sc-alert-text">
        此处配置左侧边栏的<b>折叠菜单</b>：可添加/删除分组与选项、修改标题和图标，
        点「保存」后立即生效；未保存配置时使用<b>系统默认菜单</b>。
      </div>
    </div>

    <div class="ba-v3-sc-body">
      <!-- 分组卡片 -->
      <div v-for="group in sidebar.groups" :key="group.id" class="ba-v3-sc-group">
        <div class="ba-v3-sc-group-head">
          <!-- 图标选择：emoji 网格单选 -->
          <el-popover
            placement="bottom-start"
            :width="264"
            trigger="click"
            :teleported="true"
            popper-class="ba-v3-sc-icon-popper"
          >
            <template #reference>
              <button class="ba-v3-sc-icon-btn" type="button" :title="`更换图标（当前 ${group.icon}）`">
                {{ group.icon }}
              </button>
            </template>
            <div class="ba-v3-sc-icon-grid">
              <button
                v-for="icon in SIDEBAR_ICON_OPTIONS"
                :key="icon"
                class="ba-v3-sc-icon-cell"
                :class="{ active: icon === group.icon }"
                type="button"
                @click="onPickIcon(group, icon)"
              >
                {{ icon }}
              </button>
            </div>
          </el-popover>

          <el-input
            :model-value="group.label"
            class="ba-v3-sc-group-title"
            maxlength="64"
            placeholder="分组标题"
            @update:model-value="(v: string) => sidebar.updateGroup(group.id, { label: v })"
          />

          <button class="ba-v3-sc-del" type="button" title="删除分组" @click="onRemoveGroup(group)">
            删除分组
          </button>
        </div>

        <!-- 组内选项 -->
        <div class="ba-v3-sc-items">
          <div v-for="(item, idx) in group.items" :key="item.id" class="ba-v3-sc-item">
            <el-input
              :model-value="item.label"
              class="ba-v3-sc-item-label"
              maxlength="64"
              placeholder="选项标题"
              @update:model-value="(v: string) => sidebar.updateItem(group.id, idx, { label: v })"
            />
            <el-input
              :model-value="item.prompt"
              class="ba-v3-sc-item-prompt"
              type="textarea"
              :rows="2"
              maxlength="500"
              resize="vertical"
              placeholder="点击该选项时发送的提示词"
              @update:model-value="(v: string) => sidebar.updateItem(group.id, idx, { prompt: v })"
            />
            <button
              class="ba-v3-sc-del ba-v3-sc-del-item"
              type="button"
              title="删除选项"
              @click="sidebar.removeItem(group.id, idx)"
            >
              删除
            </button>
          </div>
          <button class="ba-v3-sc-add-item" type="button" @click="sidebar.addItem(group.id)">
            + 添加选项
          </button>
        </div>
      </div>

      <!-- 空态 -->
      <div v-if="!sidebar.groups.length" class="ba-v3-sc-empty">
        当前无分组，点下方「添加分组」开始配置侧边栏
      </div>

      <!-- 底部操作区 -->
      <div class="ba-v3-sc-footer">
        <button class="ba-v3-sc-add-group" type="button" @click="sidebar.addGroup()">
          + 添加分组
        </button>
        <div class="ba-v3-sc-footer-right">
          <el-button :disabled="sidebar.saving" @click="onReset">重置为默认</el-button>
          <el-button type="primary" :loading="sidebar.saving" @click="onSave">保存</el-button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ElButton, ElInput, ElPopover } from 'element-plus'
import { confirmBox } from '@/core/confirm-box'
import { useNotify } from '@/core/notify'
import {
  useSidebarStore,
  SIDEBAR_ICON_OPTIONS,
} from '@/core/stores/sidebar'
import type { SidebarGroupConfig } from '@/core/stores/sidebar'

const sidebar = useSidebarStore()
const notify = useNotify()

// el-popover / el-input 显式 import：本组件大量动态行 + popover teleport，
// 自动导入在此不可靠（与 WorkspacePanel 弹层显式 import 先例一致）
void ElButton
void ElInput
void ElPopover

function onPickIcon(group: SidebarGroupConfig, icon: string): void {
  sidebar.updateGroup(group.id, { icon })
}

async function onRemoveGroup(group: SidebarGroupConfig): Promise<void> {
  // 组删除连带全部选项：确认防误删（同 workspace 删除知识库/文件夹/文档的 ElMessageBox 范式）
  const n = group.items.length
  const suffix = n > 0 ? `（含 ${n} 个选项）` : ''
  try {
    await confirmBox(
      `删除分组「${group.label}」${suffix}？`,
      '确认删除',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    // 取消 / Esc / 遮罩点击 = 放弃删除，不动配置
    return
  }
  sidebar.removeGroup(group.id)
}

function onReset(): void {
  sidebar.resetToDefault()
}

async function onSave(): Promise<void> {
  try {
    await sidebar.saveToServer()
    notify.success('快捷访问已保存，侧边栏立即生效', { category: 'workspace', code: 'shortcuts.save.done' })
  } catch (e) {
    // 失败保持编辑态（store groups 未被服务端回写），用户可重试或稍后再存
    console.error('[ShortcutsPanel] save sidebar config failed:', e)
    notify.error('保存失败，配置未生效，请稍后重试', { category: 'workspace', code: 'shortcuts.save.failed' })
  }
}
</script>

<style scoped lang="scss">
.ba-v3-sc-panel {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
}

// 配置说明条（复刻 .ba-v3-prefs-alert）
.ba-v3-sc-alert {
  display: flex;
  gap: 8px;
  align-items: flex-start;
  margin: 12px 16px 0;
  padding: 10px 12px;
  border: 1px solid color-mix(in srgb, var(--ba-accent-brand, #3b82f6) 25%, transparent);
  border-radius: 6px;
  background: color-mix(in srgb, var(--ba-accent-brand, #3b82f6) 8%, transparent);
  color: var(--ba-card-text);
  font-size: 12px;
  line-height: 1.6;

  svg {
    flex-shrink: 0;
    margin-top: 2px;
    color: var(--ba-accent-brand, #3b82f6);
  }

  b {
    font-weight: 600;
  }
}

.ba-v3-sc-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 12px 16px 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.ba-v3-sc-group {
  border: 1px solid var(--ba-card-border);
  border-radius: 8px;
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.ba-v3-sc-group-head {
  display: flex;
  align-items: center;
  gap: 10px;
}

.ba-v3-sc-icon-btn {
  width: 40px;
  height: 32px;
  flex-shrink: 0;
  // flex 居中 + line-height:1：emoji 字形绘制框高于常规行盒（VS16 文本型尤甚），
  // 流式排版会溢出按钮背景——必须几何居中钳制
  display: flex;
  align-items: center;
  justify-content: center;
  line-height: 1;
  background: var(--ba-card-hover-bg);
  border: 1px solid var(--ba-card-border);
  border-radius: 6px;
  font-size: 16px;
  cursor: pointer;
  transition: border-color 0.15s ease;

  &:hover {
    border-color: var(--ba-accent-brand, #3b82f6);
  }
}

.ba-v3-sc-group-title {
  flex: 1;
  min-width: 0;
}

.ba-v3-sc-del {
  flex-shrink: 0;
  background: transparent;
  border: 1px solid var(--ba-card-border);
  color: var(--ba-card-muted);
  padding: 4px 10px;
  border-radius: 4px;
  font-size: 12px;
  cursor: pointer;
  transition: all 0.15s ease;

  &:hover {
    border-color: var(--ba-status-danger, #ef4444);
    color: var(--ba-status-danger, #ef4444);
  }
}

.ba-v3-sc-del-item {
  align-self: flex-start;
}

.ba-v3-sc-items {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.ba-v3-sc-item {
  display: flex;
  gap: 8px;
  align-items: flex-start;
}

.ba-v3-sc-item-label {
  width: 200px;
  flex-shrink: 0;
}

.ba-v3-sc-item-prompt {
  flex: 1;
  min-width: 0;
}

.ba-v3-sc-add-item {
  align-self: flex-start;
  background: transparent;
  border: 1px dashed var(--ba-card-border);
  color: var(--ba-card-muted);
  padding: 5px 14px;
  border-radius: 4px;
  font-size: 12px;
  cursor: pointer;
  transition: all 0.15s ease;

  &:hover {
    border-color: var(--ba-accent-brand, #3b82f6);
    color: var(--ba-accent-brand, #3b82f6);
  }
}

.ba-v3-sc-empty {
  padding: 40px 0;
  text-align: center;
  color: var(--ba-card-muted);
  font-size: 13px;
}

.ba-v3-sc-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-top: 4px;
}

.ba-v3-sc-footer-right {
  display: flex;
  gap: 8px;
}

.ba-v3-sc-add-group {
  background: transparent;
  border: 1px dashed var(--ba-card-border);
  color: var(--ba-card-muted);
  padding: 7px 16px;
  border-radius: 4px;
  font-size: 13px;
  cursor: pointer;
  transition: all 0.15s ease;

  &:hover {
    border-color: var(--ba-accent-brand, #3b82f6);
    color: var(--ba-accent-brand, #3b82f6);
  }
}
</style>

<!-- emoji 网格弹层（teleport 到 body，非 scoped 可达）：z-index 抬过面板 100000 -->
<style lang="scss">
.ba-v3-sc-icon-popper {
  z-index: 100002;
}

.ba-v3-sc-icon-grid {
  display: grid;
  grid-template-columns: repeat(8, 1fr);
  gap: 4px;
  // 图标库 79 个 ≈ 10 行：超出滚动（防 popover 撑高越屏）
  max-height: 320px;
  overflow-y: auto;
}

.ba-v3-sc-icon-cell {
  height: 34px;
  // 同 icon-btn：flex 居中钳制 emoji 字形，防溢出 cell 背景
  display: flex;
  align-items: center;
  justify-content: center;
  line-height: 1;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 4px;
  font-size: 15px;
  cursor: pointer;
  transition: background 0.12s ease;

  &:hover {
    background: var(--ba-card-hover-bg, rgba(0, 0, 0, 0.06));
  }

  &.active {
    border-color: var(--ba-accent-brand, #3b82f6);
    background: color-mix(in srgb, var(--ba-accent-brand, #3b82f6) 10%, transparent);
  }
}
</style>
