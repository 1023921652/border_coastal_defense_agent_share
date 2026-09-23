// 主题 GROUPS / REGION_GROUPS 数据完整性校验单测（v3）
// 平面层：合法 / 漏配 / 非法 path / 空 GROUPS / 同 path 多组 / 空组
// 两级层：flattenRegionGroups 展平 / verifyRegionsIntegrity（合法 / 空 section / 空 region / 漏配）
// + isRgbaPath v3 行为（border / overlay / shadow / hover_bg / tag_bg / thumb 后缀）
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import {
  verifyGroupsIntegrity,
  verifyRegionsIntegrity,
  flattenRegionGroups,
  isRgbaPath,
  isColorField,
  isNumberField,
  isRgbaField,
  type GroupDef,
  type RegionDef,
  type FieldDef,
} from '@/modules/settings/theme/integrity'

// 合法 GROUPS：完整覆盖 88 项 v3 schema（17 组，page 组仅 bg，spa 组拆 3 段镜像 ThemePanel section）
function buildLegalGroups(): GroupDef[] {
  return [
    {
      key: 'page',
      label: '页面',
      fields: [
        { path: 'page.bg', label: '背景', type: 'color' },
      ],
    },
    {
      key: 'header',
      label: '顶部栏',
      fields: [
        { path: 'header.bg', label: '背景', type: 'color' },
        { path: 'header.text', label: '文字', type: 'color' },
        { path: 'header.title', label: '标题', type: 'color' },
        { path: 'header.border', label: '底边线', type: 'color', rgba: true },
        { path: 'header.icon', label: '图标颜色', type: 'color' },
        { path: 'header.icon_hover', label: '图标悬浮色', type: 'color' },
        { path: 'header.icon_hover_bg', label: '图标悬浮底色', type: 'color', rgba: true },
        { path: 'header.logo', label: '彩虹线主色', type: 'color' },
        { path: 'header.logo_accent', label: '彩虹线副色', type: 'color' },
      ],
    },
    {
      key: 'sidebar',
      label: '侧边栏',
      fields: [
        { path: 'sidebar.bg', label: '背景', type: 'color' },
        { path: 'sidebar.text', label: '文字', type: 'color' },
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
    {
      key: 'messages',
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
      key: 'input',
      label: '输入栏',
      fields: [
        { path: 'input.bg', label: '背景', type: 'color' },
        { path: 'input.text', label: '文字', type: 'color' },
        { path: 'input.placeholder', label: '占位符', type: 'color' },
        { path: 'input.border', label: '边框', type: 'color', rgba: true },
        { path: 'input.focus', label: '焦点', type: 'color' },
        { path: 'input.icon', label: '图标颜色', type: 'color' },
        { path: 'input.icon_hover', label: '图标悬浮色', type: 'color' },
        { path: 'input.icon_hover_bg', label: '图标悬浮底色', type: 'color', rgba: true },
        { path: 'input.send_bg', label: '发送按钮主色', type: 'color' },
        { path: 'input.send_hover', label: '发送按钮悬浮', type: 'color' },
        { path: 'input.send_text', label: '发送按钮文字', type: 'color' },
      ],
    },
    {
      key: 'button',
      label: '按钮（实心）',
      fields: [
        { path: 'button.primary', label: '主色', type: 'color' },
        { path: 'button.hover', label: '悬浮', type: 'color' },
        { path: 'button.text', label: '文字', type: 'color' },
      ],
    },
    {
      key: 'buttonLight',
      label: '按钮（浅实心）',
      fields: [
        { path: 'buttonLight.bg', label: '底色', type: 'color', rgba: true },
        { path: 'buttonLight.bg_hover', label: '悬浮底色', type: 'color', rgba: true },
        { path: 'buttonLight.border', label: '描边', type: 'color', rgba: true },
        { path: 'buttonLight.text', label: '文字', type: 'color', rgba: true },
        { path: 'buttonLight.text_hover', label: '悬浮文字', type: 'color', rgba: true },
      ],
    },
    {
      key: 'buttonPlain',
      label: '按钮（朴素 plain）',
      fields: [
        { path: 'buttonPlain.bg', label: '底色', type: 'color', rgba: true },
        { path: 'buttonPlain.bg_hover', label: '悬浮底色', type: 'color', rgba: true },
        { path: 'buttonPlain.border', label: '描边', type: 'color', rgba: true },
        { path: 'buttonPlain.text', label: '文字', type: 'color' },
        { path: 'buttonPlain.text_hover', label: '悬浮文字', type: 'color' },
      ],
    },
    {
      key: 'buttonPlainLight',
      label: '按钮（浅朴素）',
      fields: [
        { path: 'buttonPlainLight.bg', label: '底色', type: 'color', rgba: true },
        { path: 'buttonPlainLight.bg_hover', label: '悬浮底色', type: 'color', rgba: true },
        { path: 'buttonPlainLight.border', label: '描边', type: 'color', rgba: true },
        { path: 'buttonPlainLight.text', label: '文字', type: 'color', rgba: true },
        { path: 'buttonPlainLight.text_hover', label: '悬浮文字', type: 'color', rgba: true },
      ],
    },
    {
      key: 'dialog',
      label: '对话框',
      fields: [
        { path: 'dialog.bg', label: '背景', type: 'color' },
        { path: 'dialog.title', label: '标题文字', type: 'color' },
        { path: 'dialog.text', label: '正文文字', type: 'color' },
        { path: 'dialog.border', label: '边框', type: 'color', rgba: true },
        { path: 'dialog.overlay', label: '遮罩', type: 'color', rgba: true },
        { path: 'dialog.shadow', label: '阴影', type: 'color', rgba: true },
      ],
    },
    {
      key: 'accent',
      label: '强调',
      fields: [
        { path: 'accent.brand', label: '主色', type: 'color' },
        { path: 'accent.accent', label: '副色', type: 'color' },
        { path: 'accent.danger', label: '危险', type: 'color' },
        { path: 'accent.strong_border', label: '强调边框', type: 'color', rgba: true },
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
      key: 'status',
      label: '状态色',
      fields: [
        { path: 'status.success', label: '成功', type: 'color' },
        { path: 'status.warning', label: '警告', type: 'color' },
        { path: 'status.info', label: '信息', type: 'color' },
      ],
    },
    {
      key: 'scrollbar',
      label: '滚动条',
      fields: [
        { path: 'scrollbar.thumb', label: '滑块', type: 'color', rgba: true },
        { path: 'scrollbar.thumb_hover', label: '滑块悬浮', type: 'color', rgba: true },
      ],
    },
    {
      key: 'radius',
      label: '圆角',
      fields: [
        { path: 'radius.lg', label: '大', type: 'number' },
        { path: 'radius.md', label: '中', type: 'number' },
        { path: 'radius.sm', label: '小', type: 'number' },
        { path: 'radius.pill', label: '胶囊', type: 'number' },
      ],
    },
    {
      key: 'font',
      label: '字号',
      fields: [
        { path: 'font.base', label: '基础', type: 'number' },
        { path: 'font.sm', label: '小', type: 'number' },
        { path: 'font.lg', label: '大', type: 'number' },
        { path: 'font.xl', label: '超大', type: 'number' },
      ],
    },
    {
      key: 'shadow',
      label: '阴影',
      fields: [
        { path: 'shadow.sm', label: '浅', type: 'number' },
        { path: 'shadow.md', label: '中', type: 'number' },
        { path: 'shadow.lg', label: '深', type: 'number' },
      ],
    },
    {
      key: 'spaPage',
      label: '演示页-页面',
      fields: [
        { path: 'spa.bg', label: '背景', type: 'color' },
      ],
    },
    {
      key: 'spaBanner',
      label: '演示页-顶部横幅',
      fields: [
        { path: 'spa.header_bg', label: '背景', type: 'color' },
        { path: 'spa.header_title', label: '标题', type: 'color' },
        { path: 'spa.header_text', label: '文字', type: 'color' },
        { path: 'spa.header_border', label: '底边线', type: 'color', rgba: true },
      ],
    },
    {
      key: 'spaGuide',
      label: '演示页-引导卡片',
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
  ]
}

describe('verifyGroupsIntegrity', () => {
  let consoleErrorSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
  })

  afterEach(() => {
    consoleErrorSpy.mockRestore()
  })

  it('合法 GROUPS（全覆盖 88 项）不抛', () => {
    expect(() => verifyGroupsIntegrity(buildLegalGroups())).not.toThrow()
    expect(consoleErrorSpy).not.toHaveBeenCalled()
  })

  it('漏配一项（删除 button.text）抛错 + console.error 列出漏配项', () => {
    const groups = buildLegalGroups().map((g) => ({
      ...g,
      fields: g.fields.filter((f) => f.path !== 'button.text'),
    }))
    expect(() => verifyGroupsIntegrity(groups)).toThrow()
    expect(consoleErrorSpy).toHaveBeenCalledTimes(1)
    const msg = consoleErrorSpy.mock.calls[0][0] as string
    expect(msg).toContain('漏配')
    expect(msg).toContain('button.text')
  })

  it('出现非法 path（accent.typo）抛错 + console.error 列出非法项', () => {
    const groups = buildLegalGroups()
    // 在 accent 组追加一个非法 path（绕过 TS 校验用 as any）
    ;(groups[7].fields as any[]).push({ path: 'accent.typo', label: '测试', type: 'color' })

    expect(() => verifyGroupsIntegrity(groups)).toThrow()
    expect(consoleErrorSpy).toHaveBeenCalledTimes(1)
    const msg = consoleErrorSpy.mock.calls[0][0] as string
    expect(msg).toContain('非法 path')
    expect(msg).toContain('accent.typo')
  })

  it('空 GROUPS 抛错（54 项全漏）', () => {
    expect(() => verifyGroupsIntegrity([])).toThrow()
    expect(consoleErrorSpy).toHaveBeenCalledTimes(1)
    const msg = consoleErrorSpy.mock.calls[0][0] as string
    expect(msg).toContain('漏配')
    // 应该列出全部项（取首尾两个验证）
    expect(msg).toContain('page.bg')
    expect(msg).toContain('shadow.lg')
  })

  it('同 path 多组重复出现合法（不视为漏配或非法）', () => {
    const groups = buildLegalGroups()
    // 在 header 组再追加一个已存在的 path（如 page.bg）—— 模拟多组件重复显示
    ;(groups[1].fields as any[]).push({ path: 'page.bg', label: '顶栏背景同页面', type: 'color' })

    expect(() => verifyGroupsIntegrity(groups)).not.toThrow()
    expect(consoleErrorSpy).not.toHaveBeenCalled()
  })

  it('存在空组（fields=[]）抛错', () => {
    const groups = buildLegalGroups()
    groups.push({ key: 'empty', label: '空组', fields: [] })

    expect(() => verifyGroupsIntegrity(groups)).toThrow()
    expect(consoleErrorSpy).toHaveBeenCalledTimes(1)
    const msg = consoleErrorSpy.mock.calls[0][0] as string
    expect(msg).toContain('空组')
    expect(msg).toContain('empty')
  })
})

describe('isRgbaPath（v3 后缀规则）', () => {
  it('*.border 全部识别为 rgba', () => {
    expect(isRgbaPath('header.border')).toBe(true)
    expect(isRgbaPath('sidebar.border')).toBe(true)
    expect(isRgbaPath('input.border')).toBe(true)
    expect(isRgbaPath('dialog.border')).toBe(true)
    expect(isRgbaPath('card.border')).toBe(true)
  })

  it('*.overlay / *.shadow / *.strong_border 识别为 rgba', () => {
    expect(isRgbaPath('dialog.overlay')).toBe(true)
    expect(isRgbaPath('dialog.shadow')).toBe(true)
    expect(isRgbaPath('accent.strong_border')).toBe(true)
  })

  it('card / scrollbar 新后缀（hover_bg / tag_bg / thumb）识别为 rgba', () => {
    expect(isRgbaPath('card.hover_bg')).toBe(true)
    expect(isRgbaPath('card.tag_bg')).toBe(true)
    expect(isRgbaPath('scrollbar.thumb')).toBe(true)
    expect(isRgbaPath('scrollbar.thumb_hover')).toBe(true)
  })

  it('spa 新后缀（header_border / card_border）识别为 rgba', () => {
    expect(isRgbaPath('spa.header_border')).toBe(true)
    expect(isRgbaPath('spa.card_border')).toBe(true)
  })

  it('普通颜色路径识别为非 rgba', () => {
    expect(isRgbaPath('page.bg')).toBe(false)
    expect(isRgbaPath('header.title')).toBe(false)
    expect(isRgbaPath('messages.user_bg')).toBe(false)
    expect(isRgbaPath('accent.brand')).toBe(false)
    expect(isRgbaPath('card.bg')).toBe(false)
    expect(isRgbaPath('status.success')).toBe(false)
    expect(isRgbaPath('spa.bg')).toBe(false)
    expect(isRgbaPath('spa.accent')).toBe(false)
  })
})

describe('flattenRegionGroups（两级展平）', () => {
  it('按 区域→section 顺序展平全部字段（不去重、保序）', () => {
    const regions: RegionDef[] = [
      {
        key: 'chat',
        label: '聊天界面',
        sections: [
          {
            key: 'container',
            label: '页面容器',
            fields: [
              { path: 'page.bg', label: '背景', type: 'color' },
              { path: 'page.text', label: '文字', type: 'color' },
            ],
          },
          {
            key: 'bubble',
            label: '消息气泡',
            fields: [{ path: 'messages.user_bg', label: '用户背景', type: 'color' }],
          },
        ],
      },
    ]
    const flat = flattenRegionGroups(regions)
    expect(flat.map((f) => f.path)).toEqual(['page.bg', 'page.text', 'messages.user_bg'])
  })

  it('空区域输入返回空数组', () => {
    expect(flattenRegionGroups([])).toEqual([])
  })
})

describe('verifyRegionsIntegrity（v3 两级结构）', () => {
  let consoleErrorSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
  })

  afterEach(() => {
    consoleErrorSpy.mockRestore()
  })

  // 合法 REGION_GROUPS：两级结构覆盖 54 项（section 视作 group 复用平面校验）
  function buildLegalRegions(): RegionDef[] {
    return buildLegalGroups().map((g, i) => ({
      key: `region-${i}`,
      label: `区域${i}`,
      sections: [{ key: g.key, label: g.label, fields: g.fields }],
    }))
  }

  it('合法 REGION_GROUPS（全覆盖 88 项）不抛', () => {
    expect(() => verifyRegionsIntegrity(buildLegalRegions())).not.toThrow()
    expect(consoleErrorSpy).not.toHaveBeenCalled()
  })

  it('存在空 section（fields=[]）抛错 + 列出区域. section 标识', () => {
    const regions = buildLegalRegions()
    regions.push({
      key: 'emptyRegion',
      label: '空 section 区域',
      sections: [{ key: 'emptySection', label: '空 section', fields: [] }],
    })

    expect(() => verifyRegionsIntegrity(regions)).toThrow()
    const msg = consoleErrorSpy.mock.calls[0][0] as string
    expect(msg).toContain('空 section')
    expect(msg).toContain('emptyRegion.emptySection')
  })

  it('存在空区域（sections=[]）抛错', () => {
    const regions = buildLegalRegions()
    regions.push({ key: 'noSections', label: '无 section 区域', sections: [] })

    expect(() => verifyRegionsIntegrity(regions)).toThrow()
    const msg = consoleErrorSpy.mock.calls[0][0] as string
    expect(msg).toContain('空区域')
    expect(msg).toContain('noSections')
  })

  it('section 内漏配字段透传平面校验抛错（删 card.bg）', () => {
    const regions = buildLegalRegions().map((r) => ({
      ...r,
      sections: r.sections.map((s) => ({
        ...s,
        fields: s.fields.filter((f) => f.path !== 'card.bg'),
      })),
    }))

    expect(() => verifyRegionsIntegrity(regions)).toThrow()
    const msg = consoleErrorSpy.mock.calls[0][0] as string
    expect(msg).toContain('漏配')
    expect(msg).toContain('card.bg')
  })
})

describe('FieldDef type 元数据派生', () => {
  const colorField: FieldDef = { path: 'page.bg', label: '背景', type: 'color' }
  const rgbaField: FieldDef = { path: 'header.border', label: '边框', type: 'color', rgba: true }
  const numberField: FieldDef = { path: 'radius.lg', label: '大圆角', type: 'number' }

  it('isColorField / isNumberField', () => {
    expect(isColorField(colorField)).toBe(true)
    expect(isNumberField(colorField)).toBe(false)
    expect(isColorField(numberField)).toBe(false)
    expect(isNumberField(numberField)).toBe(true)
  })

  it('isRgbaField 仅对 type=color && rgba=true 返 true', () => {
    expect(isRgbaField(colorField)).toBe(false)
    expect(isRgbaField(rgbaField)).toBe(true)
    expect(isRgbaField(numberField)).toBe(false)
  })
})
