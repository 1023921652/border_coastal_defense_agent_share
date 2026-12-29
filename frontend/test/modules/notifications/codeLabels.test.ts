// 业务码标签守护测试（需求十五）
//
// ① 已知码 → 中文标签（每域抽样 + theme.save.success 专项——system.unknown 治理源头）
// ② 未映射码 → 原样返回（后端透传新码 / 历史码保持可诊断，不因字典滞后丢信息）
// ③ 漂移守护：扫描 src 全部 notify 调用行的静态码字面量，断言都在字典中——
//    未来新增 useNotify 调用漏翻译会红（模式参照 test/core/architecture.test.ts）
import { describe, it, expect } from 'vitest'
import { readFileSync, readdirSync } from 'node:fs'
import { resolve } from 'node:path'
import { codeToLabel } from '@/modules/notifications/codeLabels'

const SRC_ROOT = resolve(__dirname, '../../../src')

function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir, { withFileTypes: true })) {
    const full = resolve(dir, name.name)
    if (name.isDirectory()) walk(full, out)
    else if (/\.(ts|vue)$/.test(name.name)) out.push(full)
  }
  return out
}

describe('codeToLabel', () => {
  it('已知码返回中文标签（每域抽样）', () => {
    expect(codeToLabel('theme.save.success')).toBe('主题保存成功')
    expect(codeToLabel('theme.save.network')).toBe('主题保存失败·网络')
    expect(codeToLabel('auth.session.expired')).toBe('登录已过期')
    expect(codeToLabel('chat.export.done')).toBe('消息导出成功')
    expect(codeToLabel('system.message.copied')).toBe('已复制')
    expect(codeToLabel('workspace.category.created')).toBe('知识库创建成功')
    expect(codeToLabel('prefs.profile.applied')).toBe('偏好已应用')
    expect(codeToLabel('models.usage.load_failed')).toBe('模型用量加载失败')
    // legacy document.*（前端已无产生源，DB 历史数据仍含）
    expect(codeToLabel('document.upload.success')).toBe('入库成功')
  })

  it('未映射码原样返回（后端透传新码兜底）', () => {
    expect(codeToLabel('theme.save.some_backend_code')).toBe('theme.save.some_backend_code')
    expect(codeToLabel('system.unknown')).toBe('system.unknown')
  })
})

describe('漂移守护：src 内全部静态业务码都在字典中', () => {
  it('扫描 notify 调用行的 code 字面量', () => {
    // 单行调用：`useNotify().error('...', { ..., code: 'x.y.z' })` /
    // `notify.success('...', { ..., code: 'x.y.z' })`。theme store 三处动态
    // 模板码（code: `...` 反引号）不匹配，由字典 theme.* 条目显式覆盖
    const re = /(?:useNotify\(\)|notify)\.\w+\([^\n]*code: '([a-z0-9_.]+)'/g
    const found = new Map<string, string>() // code → 首个出处（失败信息定位用）
    for (const file of walk(SRC_ROOT)) {
      const code = readFileSync(file, 'utf8')
      for (const m of code.matchAll(re)) {
        if (!found.has(m[1])) {
          found.set(m[1], file.replaceAll('\\', '/').split('/src/')[1] ?? file)
        }
      }
    }
    // 自检：扫描本身没失效（当前全量唯一静态码 80+）
    expect(found.size).toBeGreaterThan(50)
    const missing = [...found.entries()].filter(([c]) => codeToLabel(c) === c)
    expect(
      missing.map(([c, f]) => `${c} (${f})`).join(', '),
      '存在未翻译的业务码，请同步 modules/notifications/codeLabels.ts',
    ).toBe('')
  })
})
