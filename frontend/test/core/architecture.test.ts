// 架构守护测试：模块化布局的静态规则（对应 plan §3 依赖规则）
//
// ① modules 内跨树零 import：两个模块路径兼容 ⟺ 其一是另一个的前缀
//    （chat ✗ knowledge / knowledge/workspace ✗ knowledge/document 兄弟也禁）
// ② core 不得 import modules / app（依赖倒置：core 只经 auth-context/notify 接口被实现）
// ③ 全 src 禁止旧六前缀别名（@/api @/stores @/components @/composables @/utils @/constants）
// ④ @/app 仅 app 自身可 import（装配壳无人依赖）
// ⑤ 带 HMR 段的 Pinia store 迁移后不丢 acceptHMRUpdate（点名清单）
import { describe, it, expect } from 'vitest'
import { readFileSync, readdirSync } from 'node:fs'
import { resolve, dirname, posix } from 'node:path'

const SRC_ROOT = resolve(__dirname, '../../src')

/** 惯例目录：不算模块边界（其内文件属于最近一级模块自身） */
const CONVENTIONAL_DIRS = new Set(['components', 'composables', 'utils', 'api', 'types'])
/** 省略扩展名时视为文件名（而非子模块目录）的最后一段 */
const FILENAME_LIKE = new Set([...CONVENTIONAL_DIRS, 'store', 'index'])
const LEGACY_PREFIX_RE = /^@\/(api|stores|components|composables|utils|constants)(\/|$)/
const STORES_WITH_HMR = [
  'modules/auth/store.ts',
  'modules/knowledge/document/store.ts',
  'modules/knowledge/workspace/store.ts',
]

function walk(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir, { withFileTypes: true })) {
    const full = resolve(dir, name.name)
    if (name.isDirectory()) walk(full, out)
    else if (/\.(ts|vue)$/.test(name.name)) out.push(full)
  }
  return out
}

/** src 下全部源文件（相对 posix 路径；跳过插件生成的 dts） */
function sourceFiles(): string[] {
  const root = SRC_ROOT.replaceAll('\\', '/') + '/'
  return walk(SRC_ROOT)
    .map((f) => f.replaceAll('\\', '/').replace(root, ''))
    .filter((f) => !f.startsWith('types/'))
}

/** 提取 import 说明符：`from 'x'` / 动态 `import('x')` / 副作用 `import 'x'` */
function extractSpecifiers(code: string): string[] {
  const specs: string[] = []
  for (const m of code.matchAll(/from\s*['"]([^'"]+)['"]/g)) {
    specs.push(m[1])
  }
  for (const m of code.matchAll(/import\(\s*['"]([^'"]+)['"]\s*\)/g)) {
    specs.push(m[1])
  }
  for (const m of code.matchAll(/^\s*import\s*['"]([^'"]+)['"]/gm)) {
    specs.push(m[1])
  }
  return specs
}

/** '@/x' | './x' | '../x' → src 下 posix 相对路径（不含扩展名探测，仅路径归一） */
function resolveSpecifier(spec: string, importerFile: string): string | null {
  if (spec.startsWith('@/')) return spec.slice(2)
  if (spec.startsWith('./') || spec.startsWith('../')) {
    const baseDir = dirname(posix.join('src', importerFile))
    return posix.normalize(posix.join(baseDir, spec)).replace(/^src\//, '')
  }
  return null // 第三方包（vue / pinia / element-plus ...）
}

/** 'x' 为 src 下路径（文件或目录），返回其所属模块链（modules 域用；去惯例段） */
function moduleChainOf(targetPath: string): string | null {
  // 带扩展名 → 直接去文件名；无扩展名 → 末段文件名约定（store / index / 惯例目录下的入口）
  // 与目录（'@/modules/settings' → settings/index.ts）二分，用 FILENAME_LIKE 判定
  let chain = targetPath
  if (/\.(ts|vue|scss)$/.test(chain)) chain = posix.dirname(chain)
  else {
    const last = chain.split('/').pop() ?? ''
    if (FILENAME_LIKE.has(last)) chain = posix.dirname(chain)
  }
  const segs = chain.split('/')
  // 仅处理 modules 下的路径
  if (segs[0] !== 'modules') return null
  const out: string[] = []
  for (const s of segs.slice(1)) {
    if (CONVENTIONAL_DIRS.has(s)) break // 惯例目录：归属最近一级模块
    out.push(s)
  }
  return out.join('/')
}

/** 判定函数（① 的核心算法，导出供违规样本自检） */
export function isCrossTreeViolation(sourceFile: string, targetModuleChain: string): boolean {
  const sourceChain = moduleChainOf(sourceFile)
  if (!sourceChain || !targetModuleChain) return false
  if (sourceChain === targetModuleChain) return false
  const a = sourceChain + '/'
  const b = targetModuleChain + '/'
  const compatible = a.startsWith(b) || b.startsWith(a)
  return !compatible
}

describe('architecture: 依赖规则守护', () => {
  it('① modules 内零跨树 import（祖先/后代前缀判定）', () => {
    const violations: string[] = []
    for (const file of sourceFiles()) {
      if (!file.startsWith('modules/')) continue
      const code = readFileSync(resolve(SRC_ROOT, file), 'utf-8')
      for (const spec of extractSpecifiers(code)) {
        const resolved = resolveSpecifier(spec, file)
        if (!resolved) continue
        const targetChain = moduleChainOf(resolved)
        if (targetChain && isCrossTreeViolation(file, targetChain)) {
          violations.push(`${file} → ${spec} (目标模块 ${targetChain})`)
        }
      }
    }
    expect(violations, violations.join('\n')).toEqual([])
  })

  it('①-自检 注入违规样本必须被判定为红', () => {
    expect(isCrossTreeViolation('modules/chat/components/InputBar.vue', 'knowledge')).toBe(true)
    expect(isCrossTreeViolation('modules/knowledge/workspace/store.ts', 'knowledge/document')).toBe(true)
    expect(isCrossTreeViolation('modules/knowledge/document/store.ts', 'knowledge')).toBe(false) // 子 → 父合法
    expect(isCrossTreeViolation('modules/settings/components/SettingsPanel.vue', 'settings/theme')).toBe(false) // 父组合子
  })

  it('② core 不得 import modules / app', () => {
    const violations: string[] = []
    for (const file of sourceFiles()) {
      if (!file.startsWith('core/')) continue
      const code = readFileSync(resolve(SRC_ROOT, file), 'utf-8')
      for (const spec of extractSpecifiers(code)) {
        const resolved = resolveSpecifier(spec, file)
        if (resolved && (resolved.startsWith('modules/') || resolved.startsWith('app/'))) {
          violations.push(`${file} → ${spec}`)
        }
      }
    }
    expect(violations, violations.join('\n')).toEqual([])
  })

  it('③ 全 src 禁止旧六前缀别名', () => {
    const violations: string[] = []
    for (const file of sourceFiles()) {
      const code = readFileSync(resolve(SRC_ROOT, file), 'utf-8')
      for (const spec of extractSpecifiers(code)) {
        if (LEGACY_PREFIX_RE.test(spec)) violations.push(`${file} → ${spec}`)
      }
    }
    expect(violations, violations.join('\n')).toEqual([])
  })

  it('④ @/app 仅 app 自身可 import', () => {
    const violations: string[] = []
    for (const file of sourceFiles()) {
      if (file.startsWith('app/')) continue
      const code = readFileSync(resolve(SRC_ROOT, file), 'utf-8')
      for (const spec of extractSpecifiers(code)) {
        const resolved = resolveSpecifier(spec, file)
        if (resolved && resolved.startsWith('app/')) violations.push(`${file} → ${spec}`)
      }
    }
    expect(violations, violations.join('\n')).toEqual([])
  })

  it('⑤ 带 HMR 的 store 不丢 acceptHMRUpdate', () => {
    const missing: string[] = []
    for (const store of STORES_WITH_HMR) {
      const code = readFileSync(resolve(SRC_ROOT, store), 'utf-8')
      if (!code.includes('import.meta.hot')) missing.push(store)
    }
    expect(missing, missing.join('\n')).toEqual([])
  })
})
