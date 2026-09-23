<template>
  <div class="ba-v3-theme-panel">
    <!-- 预设单选条 -->
    <div class="ba-v3-theme-presets">
      <label
        v-for="p in PRESET_OPTIONS"
        :key="p.key"
        class="ba-v3-theme-preset"
        :class="{ active: preset === p.key }"
      >
        <input
          type="radio"
          name="theme-preset"
          :value="p.key"
          :checked="preset === p.key"
          @change="onSelectPreset(p.key)"
        />
        <span class="ba-v3-theme-preset-swatch" :style="{ background: p.swatch }"></span>
        <span class="ba-v3-theme-preset-label">{{ p.label }}</span>
      </label>
    </div>

    <!-- 禁用态提示（仅预设模式显示，告知如何启用编辑） -->
    <div v-if="preset !== 'custom'" class="ba-v3-theme-disabled-hint">
      <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2">
        <circle cx="12" cy="12" r="10" />
        <line x1="12" y1="8" x2="12" y2="12" />
        <line x1="12" y1="16" x2="12.01" y2="16" />
      </svg>
      <span>当前为预设主题，切到「自定义」后可编辑颜色</span>
    </div>

    <!-- 按「界面区域 → 组件类型」两级分类（v3：5 区域 14 section 54 字段，唯一归属） -->
    <div
      class="ba-v3-theme-groups"
      :class="{ 'is-disabled': preset !== 'custom' }"
    >
      <section v-for="region in REGION_GROUPS" :key="region.key" class="ba-v3-theme-region">
        <button
          type="button"
          class="ba-v3-theme-region-header"
          :aria-expanded="expandedRegion === region.key"
          :aria-controls="`theme-region-${region.key}`"
          :disabled="preset !== 'custom'"
          @click="toggleRegion(region.key)"
        >
          <span class="ba-v3-theme-group-caret" aria-hidden="true">
            {{ expandedRegion === region.key ? '▼' : '▶' }}
          </span>
          <span class="ba-v3-theme-region-title">{{ region.label }}</span>
          <span class="ba-v3-theme-group-count">{{ regionFieldCount(region) }} 项</span>
        </button>

        <div
          v-show="expandedRegion === region.key"
          :id="`theme-region-${region.key}`"
          class="ba-v3-theme-region-body"
        >
          <section
            v-for="section in region.sections"
            :key="`${region.key}__${section.key}`"
            class="ba-v3-theme-section"
          >
            <button
              type="button"
              class="ba-v3-theme-section-header"
              :aria-expanded="isSectionExpanded(region.key, section.key)"
              :aria-controls="`theme-section-${region.key}-${section.key}`"
              :disabled="preset !== 'custom'"
              @click="toggleSection(region.key, section.key)"
            >
              <span class="ba-v3-theme-group-caret" aria-hidden="true">
                {{ isSectionExpanded(region.key, section.key) ? '▼' : '▶' }}
              </span>
              <span class="ba-v3-theme-section-title">{{ section.label }}</span>
              <span class="ba-v3-theme-group-count">{{ section.fields.length }} 项</span>
            </button>

            <div
              v-show="isSectionExpanded(region.key, section.key)"
              :id="`theme-section-${region.key}-${section.key}`"
              class="ba-v3-theme-group-body"
            >
              <template
                v-for="bucket in sectionBuckets(section)"
                :key="`${region.key}__${section.key}__${bucket.key}`"
              >
                <!-- 三级子折叠分组（如「按钮」内的 实心/朴素）；平铺 section 为无头单桶 -->
                <button
                  v-if="bucket.label"
                  type="button"
                  class="ba-v3-theme-subgroup-header"
                  :aria-expanded="isSubgroupExpanded(region.key, section.key, bucket.key)"
                  :disabled="preset !== 'custom'"
                  @click="toggleSubgroup(region.key, section.key, bucket.key)"
                >
                  <span class="ba-v3-theme-group-caret" aria-hidden="true">
                    {{ isSubgroupExpanded(region.key, section.key, bucket.key) ? '▼' : '▶' }}
                  </span>
                  <span class="ba-v3-theme-subgroup-title">{{ bucket.label }}</span>
                  <span class="ba-v3-theme-group-count">{{ bucket.fields.length }} 项</span>
                </button>
                <div
                  v-show="isSubgroupExpanded(region.key, section.key, bucket.key)"
                  class="ba-v3-theme-subgroup-body"
                >
                <div
                  v-for="f in bucket.fields"
                  :key="`${region.key}__${section.key}__${f.path}`"
                  class="ba-v3-theme-field"
                  :class="{ 'is-rgba': isRgbaField(f), 'is-number': isNumberField(f) }"
                >
                <div class="ba-v3-theme-field-row">
                  <span class="ba-v3-theme-field-label">{{ f.label }}</span>

                  <!-- number 字段：数值输入 + px 后缀 -->
                  <template v-if="isNumberField(f)">
                    <input
                      v-model.number="fieldInputs[f.path]"
                      type="number"
                      class="ba-v3-theme-num-input"
                      :disabled="preset !== 'custom'"
                      :step="getNumStep(f.path)"
                      :min="getNumMin(f.path)"
                      :max="getNumMax(f.path)"
                      :aria-label="`${section.label} ${f.label} 数值`"
                      @change="onNumInput(f.path, $event)"
                      @keydown.enter.prevent="onNumInput(f.path, $event)"
                    />
                    <span class="ba-v3-theme-num-unit">px</span>
                  </template>

                  <!-- color 字段：HEX input + el-color-picker -->
                  <template v-else>
                    <input
                      v-model="fieldInputs[f.path]"
                      class="ba-v3-theme-hex-input"
                      :class="{ invalid: !isHexInputValid(f) }"
                      :disabled="preset !== 'custom'"
                      :placeholder="getColor(f.path)"
                      size="8"
                      :aria-label="`${section.label} ${f.label} 十六进制色值`"
                      @change="onHexInput(f.path, String(fieldInputs[f.path]))"
                      @keydown.enter.prevent="onHexInput(f.path, String(fieldInputs[f.path]))"
                    />

                    <el-color-picker
                      class="ba-v3-theme-color-picker"
                      :model-value="getColor(f.path)"
                      :color-format="isRgbaField(f) ? 'rgb' : 'hex'"
                      :show-alpha="isRgbaField(f)"
                      :disabled="preset !== 'custom'"
                      popper-class="ba-v3-theme-color-picker-popper"
                      size="small"
                      :title="getColor(f.path)"
                      :aria-label="`${section.label} ${f.label} 颜色选择器`"
                      @blur="onPickerBlur"
                      @active-change="(v: string | null) => onActiveChange(f.path, v)"
                      @change="(v: string | null) => onColorPickerChange(f.path, v)"
                    />
                  </template>
                </div>
                </div>
              </div>
              </template>
            </div>
          </section>
        </div>
      </section>
    </div>

    <!-- 应用 + 重置 -->
    <div class="ba-v3-theme-footer">
      <div class="ba-v3-theme-contrast"><!-- 占位（实时对比度计算 v2 暂未启用） --></div>
      <div class="ba-v3-theme-actions">
        <button
          class="ba-v3-theme-apply"
          :class="{ dirty: settings.hasUncommittedThemeChanges }"
          :disabled="!settings.hasUncommittedThemeChanges"
          :title="
            settings.hasUncommittedThemeChanges ? '保存当前主题到云端' : '没有未保存的改动'
          "
          @click="onApply"
        >
          应用主题
        </button>
        <button class="ba-v3-theme-reset" @click="onReset">重置为默认</button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useThemeStore } from './store'
import { useNotify } from '@/core/notify'
import { registerShortcut } from '@/core/keyboard'
import {
  applyTheme,
  cloneThemeColors,
  DEFAULT_THEME,
  PRESETS,
  type ThemeColors,
  type ThemePreset,
} from './schema'
import {
  hexToRgba,
  normalizeColor,
  rgbaGetAlpha,
  rgbaToHex,
} from './color'
import {
  flattenRegionGroups,
  isNumberField,
  isRgbaField,
  verifyRegionsIntegrity,
  type FieldDef,
  type RegionDef,
  type ThemeColorPath,
} from './integrity'

const settings = useThemeStore() // 主题状态机（自 settings store 拆出；变量名沿用 settings 最小化 diff）
const notify = useNotify()

// ============ 两级 UI 分类（v3：一级=界面区域，二级=组件类型） ============
// 54 字段唯一归属（无跨组重复）；status 只在「全局样式」出现（跨区域消费，
// 重复展示会造成「改一处动多处」的错觉——工具徽章/通知/上传徽章共享它）
type RegionKey = 'topBar' | 'sidebarNav' | 'chat' | 'demoPage' | 'global'

const REGION_GROUPS: readonly RegionDef<RegionKey>[] = [
  {
    key: 'topBar',
    label: '顶部栏',
    sections: [
      {
        key: 'bar',
        label: '栏体',
        fields: [
          { path: 'header.bg', label: '背景', type: 'color' },
          { path: 'header.text', label: '文字', type: 'color' },
          { path: 'header.title', label: '标题强调', type: 'color' },
          { path: 'header.border', label: '底边线', type: 'color', rgba: true },
          { path: 'header.icon', label: '图标颜色', type: 'color' },
          { path: 'header.icon_hover', label: '图标悬浮色', type: 'color' },
          { path: 'header.icon_hover_bg', label: '图标悬浮底色', type: 'color', rgba: true },
          { path: 'header.logo', label: '彩虹线主色', type: 'color' },
          { path: 'header.logo_accent', label: '彩虹线副色', type: 'color' },
        ],
      },
    ],
  },
  {
    key: 'sidebarNav',
    label: '侧边栏',
    sections: [
      {
        key: 'menu',
        label: '菜单',
        fields: [
          { path: 'sidebar.bg', label: '背景', type: 'color' },
          { path: 'sidebar.text', label: '主文字', type: 'color' },
          { path: 'sidebar.muted', label: '次文字', type: 'color' },
          { path: 'sidebar.border', label: '分隔线', type: 'color', rgba: true },
          { path: 'sidebar.hover_bg', label: '分组悬浮底色', type: 'color', rgba: true },
          { path: 'sidebar.active', label: '菜单激活/悬浮色', type: 'color' },
          { path: 'sidebar.active_bg', label: '菜单激活底色', type: 'color', rgba: true },
          { path: 'sidebar.fold_bg', label: '折叠按钮背景', type: 'color' },
          { path: 'sidebar.fold_border', label: '折叠按钮边框', type: 'color', rgba: true },
          { path: 'sidebar.fold_hover', label: '折叠按钮悬浮', type: 'color' },
        ],
      },
    ],
  },
  {
    key: 'chat',
    label: '聊天界面',
    sections: [
      {
        key: 'main',
        label: '内容区',
        fields: [
          { path: 'page.bg', label: '背景', type: 'color' },
        ],
      },
      {
        key: 'bubble',
        label: '消息气泡',
        fields: [
          { path: 'messages.user_bg', label: '用户气泡背景', type: 'color' },
          { path: 'messages.user_text', label: '用户气泡文字', type: 'color' },
          { path: 'messages.user_hover', label: '用户气泡悬浮', type: 'color' },
          { path: 'messages.asst_bg', label: '助手气泡背景', type: 'color' },
          { path: 'messages.asst_text', label: '助手气泡文字', type: 'color' },
          { path: 'messages.asst_hover', label: '助手气泡悬浮', type: 'color' },
          { path: 'messages.link', label: '链接强调', type: 'color' },
          { path: 'messages.action', label: '操作按钮图标', type: 'color' },
          { path: 'messages.action_bg', label: '操作按钮悬浮底', type: 'color', rgba: true },
          { path: 'messages.danger', label: '失败/错误色', type: 'color' },
          { path: 'messages.warn', label: '搜索命中闪烁', type: 'color' },
          { path: 'messages.badge_success', label: '工具徽章完成色', type: 'color' },
        ],
      },
      {
        key: 'inputBar',
        label: '输入栏',
        fields: [
          { path: 'input.bg', label: '背景', type: 'color' },
          { path: 'input.text', label: '文字', type: 'color' },
          { path: 'input.placeholder', label: '占位符', type: 'color' },
          { path: 'input.border', label: '边框', type: 'color', rgba: true },
          { path: 'input.focus', label: '焦点高亮', type: 'color' },
          { path: 'input.icon', label: '图标颜色', type: 'color' },
          { path: 'input.icon_hover', label: '图标悬浮色', type: 'color' },
          { path: 'input.icon_hover_bg', label: '图标悬浮底色', type: 'color', rgba: true },
          { path: 'input.send_bg', label: '发送按钮主色', type: 'color' },
          { path: 'input.send_hover', label: '发送按钮悬浮', type: 'color' },
          { path: 'input.send_text', label: '发送按钮文字', type: 'color' },
        ],
      },
    ],
  },
  {
    key: 'demoPage',
    label: '演示页',
    sections: [
      {
        key: 'page',
        label: '页面',
        fields: [
          { path: 'spa.bg', label: '背景', type: 'color' },
        ],
      },
      {
        key: 'banner',
        label: '顶部横幅',
        fields: [
          { path: 'spa.header_bg', label: '背景', type: 'color' },
          { path: 'spa.header_title', label: '标题', type: 'color' },
          { path: 'spa.header_text', label: '文字（含用户徽章/退出）', type: 'color' },
          { path: 'spa.header_border', label: '底边线（含退出按钮边框）', type: 'color', rgba: true },
        ],
      },
      {
        key: 'guide',
        label: '引导卡片',
        fields: [
          { path: 'spa.card_bg', label: '卡片背景', type: 'color' },
          { path: 'spa.card_border', label: '卡片边框', type: 'color', rgba: true },
          { path: 'spa.card_title', label: '卡片标题', type: 'color' },
          { path: 'spa.card_text', label: '正文文字', type: 'color' },
          { path: 'spa.feature_bg', label: '特性块背景', type: 'color' },
          { path: 'spa.accent', label: '特性块标题', type: 'color' },
          { path: 'spa.danger', label: '退出按钮悬浮色', type: 'color' },
        ],
      },
    ],
  },
  {
    key: 'global',
    label: '全局样式',
    sections: [
      {
        key: 'dialog',
        label: '对话框',
        fields: [
          { path: 'dialog.bg', label: '背景', type: 'color' },
          { path: 'dialog.title', label: '标题文字', type: 'color' },
          { path: 'dialog.text', label: '正文文字', type: 'color' },
          { path: 'dialog.border', label: '边框', type: 'color', rgba: true },
          { path: 'dialog.overlay', label: '遮罩色（含图片灯箱）', type: 'color', rgba: true },
          { path: 'dialog.shadow', label: '阴影色', type: 'color', rgba: true },
        ],
      },
      {
        key: 'button',
        label: '按钮',
        fields: [
          { path: 'button.primary', label: '主色', type: 'color', group: '实心按钮' },
          { path: 'button.hover', label: '悬浮态', type: 'color', group: '实心按钮' },
          { path: 'button.text', label: '按钮文字', type: 'color', group: '实心按钮' },
          { path: 'buttonLight.bg', label: '底色', type: 'color', rgba: true, group: '浅实心按钮' },
          { path: 'buttonLight.bg_hover', label: '悬浮底色', type: 'color', rgba: true, group: '浅实心按钮' },
          { path: 'buttonLight.border', label: '描边', type: 'color', rgba: true, group: '浅实心按钮' },
          { path: 'buttonLight.text', label: '文字', type: 'color', rgba: true, group: '浅实心按钮' },
          { path: 'buttonLight.text_hover', label: '悬浮文字', type: 'color', rgba: true, group: '浅实心按钮' },
          { path: 'buttonPlain.bg', label: '底色', type: 'color', rgba: true, group: '朴素按钮' },
          { path: 'buttonPlain.bg_hover', label: '悬浮底色', type: 'color', rgba: true, group: '朴素按钮' },
          { path: 'buttonPlain.border', label: '描边', type: 'color', rgba: true, group: '朴素按钮' },
          { path: 'buttonPlain.text', label: '文字', type: 'color', group: '朴素按钮' },
          { path: 'buttonPlain.text_hover', label: '悬浮文字', type: 'color', group: '朴素按钮' },
          { path: 'buttonPlainLight.bg', label: '底色', type: 'color', rgba: true, group: '浅朴素按钮' },
          { path: 'buttonPlainLight.bg_hover', label: '悬浮底色', type: 'color', rgba: true, group: '浅朴素按钮' },
          { path: 'buttonPlainLight.border', label: '描边', type: 'color', rgba: true, group: '浅朴素按钮' },
          { path: 'buttonPlainLight.text', label: '文字', type: 'color', rgba: true, group: '浅朴素按钮' },
          { path: 'buttonPlainLight.text_hover', label: '悬浮文字', type: 'color', rgba: true, group: '浅朴素按钮' },
        ],
      },
      {
        key: 'card',
        label: '卡片',
        fields: [
          { path: 'card.bg', label: '背景', type: 'color' },
          { path: 'card.text', label: '主文字', type: 'color' },
          { path: 'card.muted', label: '次文字', type: 'color' },
          { path: 'card.border', label: '边框', type: 'color', rgba: true },
          { path: 'card.hover_bg', label: '悬浮底色', type: 'color', rgba: true },
          { path: 'card.tag_bg', label: '标签底色', type: 'color', rgba: true },
        ],
      },
      {
        key: 'accent',
        label: '强调色',
        fields: [
          { path: 'accent.brand', label: '品牌主色', type: 'color' },
          { path: 'accent.accent', label: '品牌副色', type: 'color' },
          { path: 'accent.danger', label: '危险色', type: 'color' },
          { path: 'accent.strong_border', label: '强调边框', type: 'color', rgba: true },
        ],
      },
      {
        key: 'status',
        label: '状态色',
        fields: [
          { path: 'status.success', label: '成功（含工具完成/上传成功）', type: 'color' },
          { path: 'status.warning', label: '警告（含解析中/待处理）', type: 'color' },
          { path: 'status.info', label: '信息（含进行中/普通通知）', type: 'color' },
        ],
      },
      {
        key: 'scrollbar',
        label: '滚动条',
        fields: [
          { path: 'scrollbar.thumb', label: '滑块颜色', type: 'color', rgba: true },
          { path: 'scrollbar.thumb_hover', label: '滑块悬浮色', type: 'color', rgba: true },
        ],
      },
      {
        key: 'radius',
        label: '圆角',
        fields: [
          { path: 'radius.lg', label: '大圆角', type: 'number' },
          { path: 'radius.md', label: '中圆角', type: 'number' },
          { path: 'radius.sm', label: '小圆角', type: 'number' },
          { path: 'radius.pill', label: '胶囊圆角', type: 'number' },
        ],
      },
      {
        key: 'font',
        label: '字号',
        fields: [
          { path: 'font.base', label: '基础字号', type: 'number' },
          { path: 'font.sm', label: '小字号', type: 'number' },
          { path: 'font.lg', label: '大字号', type: 'number' },
          { path: 'font.xl', label: '超大字号', type: 'number' },
        ],
      },
      {
        key: 'shadow',
        label: '阴影',
        fields: [
          { path: 'shadow.sm', label: '浅阴影（alpha）', type: 'number' },
          { path: 'shadow.md', label: '中阴影（alpha）', type: 'number' },
          { path: 'shadow.lg', label: '深阴影（alpha）', type: 'number' },
        ],
      },
    ],
  },
]

// 区域聚合字段数（region header 右侧计数）
function regionFieldCount(region: RegionDef<RegionKey>): number {
  return region.sections.reduce((n, s) => n + s.fields.length, 0)
}

// DEV 启动校验：REGION_GROUPS 全覆盖 54 项 CSS 变量 + 无 typo + 无空组/空 section
// prod 零开销（条件编译剔除）；单测并行覆盖
if (import.meta.env.DEV) {
  verifyRegionsIntegrity(REGION_GROUPS)
}

// 两级展平：渲染层索引用（54 项唯一归属，无重复）
const ALL_FIELD_DEFS: readonly FieldDef[] = flattenRegionGroups(REGION_GROUPS)

// path → FieldDef 元数据 Map：模块顶层一次构建，渲染期 O(1) 查询
const FIELD_DEF_BY_PATH = new Map<ThemeColorPath, FieldDef>()
for (const f of ALL_FIELD_DEFS) {
  if (!FIELD_DEF_BY_PATH.has(f.path)) {
    FIELD_DEF_BY_PATH.set(f.path, f)
  }
}
function getFieldDef(path: ThemeColorPath): FieldDef {
  return FIELD_DEF_BY_PATH.get(path) ?? { path, label: path, type: 'color' }
}

// number 字段的 step / min / max：按字段类型给
function getNumStep(path: ThemeColorPath): number {
  if (path.startsWith('shadow.')) return 0.05
  if (path.startsWith('radius.')) return 1
  if (path.startsWith('font.')) return 1
  return 1
}
function getNumMin(path: ThemeColorPath): number {
  if (path.startsWith('shadow.')) return 0
  if (path.startsWith('radius.')) return 0
  if (path.startsWith('font.')) return 8
  return 0
}
function getNumMax(path: ThemeColorPath): number {
  if (path.startsWith('shadow.')) return 1
  if (path.startsWith('radius.')) return 9999
  if (path.startsWith('font.')) return 100
  return 1000
}

const PRESET_OPTIONS: { key: ThemePreset; label: string; swatch: string }[] = [
  { key: 'ocean_blue', label: PRESETS.ocean_blue.label, swatch: PRESETS.ocean_blue.colors.accent.brand },
  { key: 'blue_white', label: PRESETS.blue_white.label, swatch: PRESETS.blue_white.colors.accent.brand },
  { key: 'red_white', label: PRESETS.red_white.label, swatch: PRESETS.red_white.colors.accent.brand },
  { key: 'custom', label: '自定义', swatch: '#ffffff' },
]

// ===== 本地编辑态 =====
// colors：当前编辑中的颜色副本（即时驱动 applyTheme 通过 settings.applyLocalTheme）
// preset：当前预设 key（改任意颜色 → 自动 'custom'）
const colors = reactive<ThemeColors>(cloneThemeColors(settings.theme.colors))
const preset = ref<ThemePreset>(settings.theme.preset)

// 预览态：拖动色板期间实时预览，但不写 colors / settings.theme（保持 dirty 干净）
// - path：当前正在预览的字段；null = 无预览
// - color：@active-change 实时返回的预览色
// - original：打开色板时的原色（关闭未确认 / 复位时还原用）
const preview = reactive<{
  path: ThemeColorPath | null
  color: string | null
  original: string | null
}>({
  path: null,
  color: null,
  original: null,
})

// 统一输入框双向绑定（同时支持 hex 字符串与 number 值）
// key 是 ThemeColorPath 单值；number 字段存 number，color 字段存 string
const fieldInputs = reactive<Record<string, string | number>>(initFieldInputs())
function initFieldInputs(): Record<string, string | number> {
  const obj: Record<string, string | number> = {}
  for (const f of ALL_FIELD_DEFS) {
    if (f.type === 'number') {
      obj[f.path] = getNumber(f.path)
    } else {
      obj[f.path] = rawToHexDisplay(getColor(f.path), isRgbaField(f))
    }
  }
  return obj
}

// 两级折叠状态：一级区域单开（手风琴），二级 section 独立多开
// section key = `${region}.${section}`；区域收起再展开时 section 记忆保留
const expandedRegion = ref<RegionKey | null>('chat')
const expandedSections = ref(new Set<string>())

function isSectionExpanded(region: RegionKey, section: string): boolean {
  return expandedSections.value.has(`${region}.${section}`)
}

function toggleRegion(key: RegionKey): void {
  if (preset.value !== 'custom') return
  if (expandedRegion.value === key) {
    expandedRegion.value = null
    return
  }
  expandedRegion.value = key
  // 单 section 区域：展开时自动展开其唯一子菜单（顶部栏→栏体 / 侧边栏→菜单 / 全局浮层→对话框）
  const region = REGION_GROUPS.find((r) => r.key === key)
  if (region && region.sections.length === 1) {
    expandedSections.value.add(`${key}.${region.sections[0].key}`)
  }
}

function toggleSection(region: RegionKey, section: string): void {
  if (preset.value !== 'custom') return
  const key = `${region}.${section}`
  if (expandedSections.value.has(key)) {
    expandedSections.value.delete(key)
  } else {
    expandedSections.value.add(key)
  }
}

// ===== 三级子折叠分组（section 内，如「按钮」→ 实心/朴素）=====
// 字段按 FieldDef.group 连续分桶；无 group 标记的 section 为单桶（无子头，行为同旧版平铺）
interface FieldBucket {
  key: string
  label: string | null
  fields: FieldDef[]
}

function sectionBuckets(section: RegionDef<RegionKey>['sections'][number]): FieldBucket[] {
  const buckets: FieldBucket[] = []
  for (const f of section.fields) {
    const label = f.group ?? null
    const last = buckets[buckets.length - 1]
    if (last && last.label === label) {
      last.fields.push(f)
    } else {
      buckets.push({ key: label ?? 'default', label, fields: [f] })
    }
  }
  return buckets
}

// 默认展开：收起才记入集合（与 section 的 has=展开 语义相反，避免新子组默认收起）
const collapsedSubgroups = ref(new Set<string>())

function isSubgroupExpanded(region: RegionKey, section: string, group: string): boolean {
  return !collapsedSubgroups.value.has(`${region}.${section}.${group}`)
}

function toggleSubgroup(region: RegionKey, section: string, group: string): void {
  if (preset.value !== 'custom') return
  const key = `${region}.${section}.${group}`
  if (collapsedSubgroups.value.has(key)) {
    collapsedSubgroups.value.delete(key)
  } else {
    collapsedSubgroups.value.add(key)
  }
}

// 外部 theme 变化时（登录加载 / 登出重置）→ 同步本地
watch(
  () => settings.theme,
  (t) => {
    // 防御：t.colors 可能因 store 异常状态为 null/undefined，跳过避免连锁 throw
    if (!t?.colors) return
    try {
      Object.assign(colors, cloneThemeColors(t.colors))
      preset.value = t.preset
      Object.assign(fieldInputs, initFieldInputs())
    } catch (e) {
      console.warn('[ThemePanel] sync from store failed:', e)
    }
  },
  { deep: true },
)

// ===== 读取（防御式：try/catch + DEFAULT_THEME fallback，渲染不中断） =====
function getColor(path: ThemeColorPath): string {
  try {
    const [cat, field] = path.split('.')
    const v = (colors as any)[cat]?.[field]
    if (typeof v === 'string' && v.length > 0) return v
    // 兜底：理论上不会发生（sanitizeTheme 保证），防御 colors 被外部破坏
    const fallback = (DEFAULT_THEME.colors as any)[cat]?.[field]
    if (typeof fallback === 'string') return fallback
    return '#000000'
  } catch (e) {
    if (import.meta.env.DEV) console.error('[ThemePanel] getColor failed:', path, e)
    return '#000000'
  }
}

function getNumber(path: ThemeColorPath): number {
  try {
    const [cat, field] = path.split('.')
    const v = (colors as any)[cat]?.[field]
    if (typeof v === 'number' && Number.isFinite(v)) return v
    const fallback = (DEFAULT_THEME.colors as any)[cat]?.[field]
    if (typeof fallback === 'number') return fallback
    return 0
  } catch (e) {
    if (import.meta.env.DEV) console.error('[ThemePanel] getNumber failed:', path, e)
    return 0
  }
}

function setColor(path: ThemeColorPath, value: string): void {
  try {
    const [cat, field] = path.split('.')
    if (!(cat in colors) || !(field in (colors as any)[cat])) {
      if (import.meta.env.DEV) console.error('[ThemePanel] setColor invalid path:', path)
      return // 静默丢弃，不污染 colors
    }
    ;(colors as any)[cat][field] = value
  } catch (e) {
    if (import.meta.env.DEV) console.error('[ThemePanel] setColor failed:', path, e)
  }
}

function setNumber(path: ThemeColorPath, value: number): void {
  try {
    const [cat, field] = path.split('.')
    if (!(cat in colors) || !(field in (colors as any)[cat])) {
      if (import.meta.env.DEV) console.error('[ThemePanel] setNumber invalid path:', path)
      return
    }
    ;(colors as any)[cat][field] = value
  } catch (e) {
    if (import.meta.env.DEV) console.error('[ThemePanel] setNumber failed:', path, e)
  }
}

function rawToHexDisplay(raw: string, isRgba: boolean): string {
  if (isRgba) {
    return rgbaToHex(raw) ?? raw
  }
  return normalizeColor(raw) ?? raw
}

function isHexInputValid(f: FieldDef): boolean {
  if (f.type !== 'color') return true // number 字段不参与 hex 校验
  const v = String(fieldInputs[f.path] ?? '')
  if (isRgbaField(f)) {
    return rgbaToHex(v) !== null || normalizeColor(v) !== null
  }
  return normalizeColor(v) !== null
}

// 本地预览：写 :root CSS vars + store.theme，不 PUT
function applyLocal(): void {
  settings.applyLocalTheme({
    version: settings.theme.version,
    preset: preset.value,
    colors: cloneThemeColors(colors),
  })
}

// 预览态合并：浅拷贝 colors，预览命中字段临时覆盖；直接 applyTheme 不写 store（保持 dirty 干净）
function applyThemeWithPreview(): void {
  const merged = cloneThemeColors(colors)
  if (preview.path && preview.color !== null) {
    const [cat, field] = preview.path.split('.')
    ;(merged as any)[cat][field] = preview.color
  }
  applyTheme({
    version: settings.theme.version,
    preset: preset.value,
    colors: merged,
  })
}

// ============ 色板实时预览生命周期 ============
function onActiveChange(path: ThemeColorPath, v: string | null): void {
  if (preset.value !== 'custom') return
  if (preview.path !== null && preview.path !== path) {
    onPickerCloseUnconfirmed()
  }
  if (preview.path !== path) {
    preview.path = path
    preview.original = getColor(path)
    setupCloseWatchers()
  }
  preview.color = v
  if (v !== null) {
    fieldInputs[path] = rawToHexDisplay(v, isRgbaField(getFieldDef(path)))
  }
  applyThemeWithPreview()
}

function onColorPickerChange(path: ThemeColorPath, v: string | null): void {
  teardownCloseWatchers()

  if (v === null || v === '') {
    resetPreview(path)
    return
  }

  const def = getFieldDef(path)
  const normalized = isRgbaField(def) ? normalizeRgba(v) : normalizeColor(v)
  if (!normalized) {
    console.warn('[ThemePanel] color-picker returned invalid value:', v)
    resetPreview(path)
    return
  }

  setColor(path, normalized)
  fieldInputs[path] = rawToHexDisplay(normalized, isRgbaField(def))
  switchToCustom()
  resetPreview(path, /* keepApplied */ true)
  applyLocal()
}

function resetPreview(path: ThemeColorPath, keepApplied = false): void {
  preview.path = null
  preview.color = null
  preview.original = null
  if (!keepApplied) {
    fieldInputs[path] = rawToHexDisplay(getColor(path), isRgbaField(getFieldDef(path)))
    applyTheme(settings.theme)
  }
}

function onPickerBlur(): void {
  nextTick(() => {
    if (preview.path !== null) {
      onPickerCloseUnconfirmed()
    }
  })
}

function onGlobalEsc(): void {
  if (preview.path === null) return
  // setTimeout 保留原时序：让 el-color-picker 自身的 blur/close 先收尾
  setTimeout(() => {
    if (preview.path !== null) {
      onPickerCloseUnconfirmed()
    }
  }, 0)
}

function onPickerCloseUnconfirmed(): void {
  if (preview.path === null) return
  const path = preview.path
  preview.path = null
  preview.color = null
  preview.original = null
  fieldInputs[path] = rawToHexDisplay(getColor(path), isRgbaField(getFieldDef(path)))
  applyTheme(settings.theme)
  teardownCloseWatchers()
}

// picker 打开期间注册 modal 级 Esc（400）：压过 Panel Esc 链（100），
// 按 Esc 只关色板不切视图（旧实现 capture 不拦截冒泡，会连带触发视图切换）
let disposePickerEsc: (() => void) | null = null
function setupCloseWatchers(): void {
  disposePickerEsc?.()
  disposePickerEsc = registerShortcut({
    id: 'theme-panel.picker-close',
    combo: 'escape',
    kind: 'modal',
    allowInInput: true,
    handler: onGlobalEsc,
  })
}
function teardownCloseWatchers(): void {
  disposePickerEsc?.()
  disposePickerEsc = null
}

// ===== 写入 =====
function onSelectPreset(key: ThemePreset): void {
  if (key === 'custom') {
    preset.value = 'custom'
    applyLocal()
    return
  }
  if (preset.value === 'custom' && !confirmDiscardIfDirty(key)) return
  preset.value = key
  Object.assign(colors, cloneThemeColors(PRESETS[key].colors))
  Object.assign(fieldInputs, initFieldInputs())
  applyLocal()
}

function confirmDiscardIfDirty(_target: ThemePreset): boolean {
  void _target
  return true
}

function onHexInput(path: ThemeColorPath, input: string): void {
  const def = getFieldDef(path)
  const isRgba = isRgbaField(def)
  const normalized = isRgba ? rgbaToHex(input) : normalizeColor(input)
  if (!normalized) {
    fieldInputs[path] = rawToHexDisplay(getColor(path), isRgba)
    return
  }
  if (isRgba) {
    const origAlpha = rgbaGetAlpha(getColor(path)) ?? 0.5
    const hex = normalizeColor(input) ?? '#000000'
    const rebuilt = hexToRgba(hex, origAlpha) ?? getColor(path)
    setColor(path, rebuilt)
  } else {
    setColor(path, normalized)
  }
  switchToCustom()
  applyLocal()
}

// number 字段输入处理：clamp 到合法范围
function onNumInput(path: ThemeColorPath, e: Event): void {
  const def = getFieldDef(path)
  if (def.type !== 'number') return
  const target = e.target as HTMLInputElement
  const parsed = parseFloat(target.value)
  if (!Number.isFinite(parsed)) {
    fieldInputs[path] = getNumber(path)
    return
  }
  const min = getNumMin(path)
  const max = getNumMax(path)
  const clamped = Math.min(Math.max(parsed, min), max)
  fieldInputs[path] = clamped
  setNumber(path, clamped)
  switchToCustom()
  applyLocal()
}

function normalizeRgba(s: string): string | null {
  if (typeof s !== 'string') return null
  const trimmed = s.trim()
  if (!/^rgba?\(/i.test(trimmed)) return null
  return rgbaGetAlpha(trimmed) !== null ? trimmed : null
}

function switchToCustom(): void {
  if (preset.value !== 'custom') preset.value = 'custom'
}

async function onApply(): Promise<void> {
  await settings.commitTheme()
  if (!settings.hasUncommittedThemeChanges) {
    notify.success('主题已保存', { category: 'system', code: 'theme.save.success' })
  }
}

function onReset(): void {
  Object.assign(colors, cloneThemeColors(DEFAULT_THEME.colors))
  preset.value = DEFAULT_THEME.preset
  Object.assign(fieldInputs, initFieldInputs())
  void settings.resetToDefaultAndPersist()
}

onBeforeUnmount(() => {
  teardownCloseWatchers()
  // 无条件恢复 committed 快照（幂等）：
  // - dirty：丢弃未提交改动（原逻辑）
  // - 非 dirty：清除色板拖动留下的预览残留——applyThemeWithPreview 直接写 :root，
  //   拖回原值时 colors 不变（不 dirty）但 :root 已被预览污染，必须重刷
  settings.revertLocalTheme()
  Object.assign(colors, cloneThemeColors(settings.theme.colors))
  preset.value = settings.theme.preset
  Object.assign(fieldInputs, initFieldInputs())
})
</script>

<style scoped lang="scss">
.ba-v3-theme-panel {
  padding: 12px 16px 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

// ===== 预设单选条 =====
.ba-v3-theme-presets {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 6px;
}

.ba-v3-theme-disabled-hint {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  background: var(--ba-status-warning-dim);
  border: 1px solid color-mix(in srgb, var(--ba-status-warning) 45%, transparent);
  border-radius: var(--ba-radius-sm);
  color: var(--ba-status-warning);
  font-size: 11px;
  line-height: 1.4;

  svg {
    flex-shrink: 0;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
}

.ba-v3-theme-preset {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 8px;
  border-radius: var(--ba-radius-sm);
  border: 1px solid var(--ba-card-border);
  cursor: pointer;
  background: var(--ba-card-bg);
  transition: all 0.15s;
  font-size: 12px;
  color: var(--ba-card-text);

  input[type='radio'] {
    margin: 0;
    accent-color: var(--ba-accent-brand, #3b82f6);
    cursor: pointer;
  }

  &:hover {
    background: var(--ba-card-hover-bg);
    border-color: var(--ba-accent-strong-border);
  }

  &.active {
    // 预设卡选中态归浅实心级（与登录页企业选中卡同语义的选择态联动）
    background: var(--ba-button-light-bg, rgba(59, 130, 246, 0.1));
    border-color: var(--ba-button-light-border, rgba(59, 130, 246, 0.3));
    color: var(--ba-card-text);
  }
}

.ba-v3-theme-preset-swatch {
  width: 14px;
  height: 14px;
  border-radius: var(--ba-radius-sm);
  border: 1px solid var(--ba-card-border);
  flex-shrink: 0;
}

.ba-v3-theme-preset-label {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

// ===== 分组 =====
.ba-v3-theme-groups {
  display: flex;
  flex-direction: column;
  gap: 8px;

  &.is-disabled {
    filter: saturate(0.4);
    opacity: 0.7;

    .ba-v3-theme-field-row,
    .ba-v3-theme-field-label,
    .ba-v3-theme-color-picker,
    .ba-v3-theme-hex-input,
    .ba-v3-theme-num-input {
      cursor: not-allowed;
    }

    .ba-v3-theme-field-label {
      color: var(--ba-card-muted);
    }
  }
}

// ===== 一级：区域 =====
.ba-v3-theme-region {
  border: 1px solid var(--ba-card-border);
  border-radius: var(--ba-radius-sm);
  overflow: hidden;
}

.ba-v3-theme-region-header {
  appearance: none;
  background: var(--ba-card-hover-bg);
  border: none;
  width: 100%;
  text-align: left;
  font: inherit;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 9px 10px;
  cursor: pointer;
  user-select: none;
  font-size: 13px;
  color: var(--ba-card-text);
  font-weight: 600;
  transition: background 0.15s, color 0.15s;

  &:hover:not(:disabled) {
    background: var(--ba-card-hover-bg);
  }

  &:focus-visible {
    outline: 2px solid var(--ba-accent-brand, #3b82f6);
    outline-offset: -2px;
  }

  &:disabled {
    cursor: not-allowed;
    color: var(--ba-card-muted);
  }
}

.ba-v3-theme-region-title {
  flex: 1;
}

.ba-v3-theme-region-body {
  // 顶部 padding 使一级标题条与首个二级分组盒分离（此前为 0 导致紧邻）
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

// ===== 二级：组件 section =====
.ba-v3-theme-section {
  border: 1px solid var(--ba-card-border);
  border-radius: var(--ba-radius-sm);
  overflow: hidden;
}

.ba-v3-theme-section-header {
  appearance: none;
  background: var(--ba-card-bg);
  border: none;
  width: 100%;
  text-align: left;
  font: inherit;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  cursor: pointer;
  user-select: none;
  font-size: 12px;
  color: var(--ba-card-text);
  font-weight: 500;
  transition: background 0.15s, color 0.15s;

  &:hover:not(:disabled) {
    background: var(--ba-card-hover-bg);
  }

  &:focus-visible {
    outline: 2px solid var(--ba-accent-brand, #3b82f6);
    outline-offset: -2px;
  }

  &:disabled {
    cursor: not-allowed;
    color: var(--ba-card-muted);
  }
}

.ba-v3-theme-section-title {
  flex: 1;
}

.ba-v3-theme-group-caret {
  font-size: 10px;
  color: var(--ba-card-muted);
  flex-shrink: 0;
}

.ba-v3-theme-group-count {
  font-size: 11px;
  color: var(--ba-card-muted);
  font-weight: normal;
}

.ba-v3-theme-group-body {
  padding: 6px 8px 8px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

// ===== 单项 =====
// 三级子折叠分组头（section 内，如「按钮」→ 实心/朴素）：复用 section-header 视觉，缩进 + 弱一档
.ba-v3-theme-subgroup-header {
  appearance: none;
  background: transparent;
  border: none;
  width: 100%;
  text-align: left;
  font: inherit;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 5px 4px 5px 16px;
  cursor: pointer;
  user-select: none;
  font-size: 12px;
  color: var(--ba-card-muted);
  transition: color 0.15s;

  &:hover:not(:disabled) {
    color: var(--ba-card-text);
  }

  &:focus-visible {
    outline: 2px solid var(--ba-accent-brand, #3b82f6);
    outline-offset: -2px;
  }

  &:disabled {
    cursor: not-allowed;
  }
}

.ba-v3-theme-subgroup-title {
  flex: 1;
}

.ba-v3-theme-subgroup-body {
  // 子组字段行与子组头错开层次：总缩进 8+36+16=60px，明显深于子组头文字起点(~42px)
  padding-left: 30px;
}

.ba-v3-theme-field {
  padding: 4px 0;
  // 字段行统一左缩进：修复与折叠头的层级倒挂（平铺字段 24px / 子组字段 36px，均深于所属折叠头）
  padding-left: 5px;
  border-bottom: 1px solid var(--ba-card-border);

  &:last-child {
    border-bottom: none;
  }
}

.ba-v3-theme-field-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 2px 0;
}

.ba-v3-theme-field-label {
  flex: 1;
  font-size: 12px;
  color: var(--ba-card-text);
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ba-v3-theme-hex-input {
  width: 80px;
  padding: 3px 6px;
  background: var(--ba-card-bg);
  border: 1px solid var(--ba-card-border);
  border-radius: var(--ba-radius-sm);
  color: var(--ba-card-text);
  font-size: 11px;
  font-family: 'Monaco', 'Menlo', monospace;
  text-transform: lowercase;
  outline: none;

  &:focus {
    border-color: var(--ba-accent-brand, #3b82f6);
  }

  &.invalid {
    border-color: var(--ba-accent-danger);
    color: var(--ba-accent-danger);
  }

  &:disabled {
    opacity: 0.45;
    cursor: not-allowed;
    color: var(--ba-card-muted);
  }
}

// number 输入框（圆角/字号/阴影 alpha）
.ba-v3-theme-num-input {
  width: 64px;
  padding: 3px 6px;
  background: var(--ba-card-bg);
  border: 1px solid var(--ba-card-border);
  border-radius: var(--ba-radius-sm);
  color: var(--ba-card-text);
  font-size: 11px;
  font-family: 'Monaco', 'Menlo', monospace;
  outline: none;

  &:focus {
    border-color: var(--ba-accent-brand, #3b82f6);
  }

  &:disabled {
    opacity: 0.45;
    cursor: not-allowed;
    color: var(--ba-card-muted);
  }

  // 隐藏原生 number 上下箭头（视觉简洁）
  &::-webkit-inner-spin-button,
  &::-webkit-outer-spin-button {
    -webkit-appearance: none;
    margin: 0;
  }
}

.ba-v3-theme-num-unit {
  font-size: 11px;
  color: var(--ba-card-muted);
  flex-shrink: 0;
}

.ba-v3-theme-color-picker {
  flex-shrink: 0;

  :deep(.el-color-picker__trigger) {
    width: 36px;
    height: 22px;
    padding: 0;
    border-radius: var(--ba-radius-sm);
    border-color: var(--ba-card-border);
  }

  :deep(.el-color-picker__color-inner) {
    border-radius: 2px;
  }

  &.is-disabled {
    opacity: 0.45;
    cursor: not-allowed;

    :deep(.el-color-picker__trigger) {
      border-color: var(--ba-card-border);

      &:hover {
        border-color: var(--ba-card-border);
      }
    }

    :deep(.el-color-picker__color-inner) {
      filter: grayscale(0.3);
    }
  }
}

// ===== 底部 =====
.ba-v3-theme-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-top: 8px;
  border-top: 1px solid var(--ba-card-border);
}

.ba-v3-theme-actions {
  display: flex;
  gap: 8px;
}

.ba-v3-theme-apply {
  padding: 4px 14px;
  background: transparent;
  border: 1px solid var(--ba-card-border);
  color: var(--ba-card-text);
  border-radius: var(--ba-radius-sm);
  cursor: not-allowed;
  font-size: 11px;
  transition: all 0.15s;

  &:disabled {
    opacity: 0.5;
  }

  &.dirty {
    // dirty 态归浅实心级：可应用时 tint 底 + 浅实心描边
    background: var(--ba-button-light-bg, rgba(59, 130, 246, 0.1));
    border-color: var(--ba-button-light-border, rgba(59, 130, 246, 0.3));
    color: var(--ba-button-light-text, #ffffff);
    cursor: pointer;

    &:hover {
      background: var(--ba-button-light-bg-hover, rgba(37, 99, 235, 0.3));
    }
  }
}

.ba-v3-theme-contrast {
  display: flex;
  gap: 12px;
  font-size: 11px;
}

.ba-v3-theme-reset {
  padding: 4px 12px;
  background: transparent;
  border: 1px solid var(--ba-card-border);
  color: var(--ba-card-text);
  border-radius: var(--ba-radius-sm);
  cursor: pointer;
  font-size: 11px;

  // 「重置为默认」归朴素级：hover 不再借实心组的 button-hover，改用朴素组 hover 字色
  &:hover {
    border-color: var(--ba-button-plain-text-hover, var(--ba-accent-brand, #3b82f6));
    color: var(--ba-button-plain-text-hover, var(--ba-accent-brand, #3b82f6));
  }
}
</style>
