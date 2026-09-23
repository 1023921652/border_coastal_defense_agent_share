// 同步智能助手 SDK 产物：../frontend/dist → 本项目 public/
//
// 由 npm 钩子（predev / prebuild）自动执行，幂等可重跑：
//  1. 前置检查 ../frontend/dist/defense-assistant.js 存在（缺失给中文指引退出非零）
//  2. UMD bundle → public/assistant/defense-assistant.js
//  3. 主样式撞名规范化：dist 下 defense-assistant*.css 取「字节数最大者」
//     （~453KB，全量 EP + theme + SFC；文件名 2/3 是 hljs 资源撞名追加的编号，
//     前端重建后编号会漂移）→ 统一拷为 public/assistant/defense-assistant.css
//     （loader 只认这个名字）
//  4. 其余小 css（~1KB hljs 浅/深主题）原名拷到 public/ 根 —— SDK 运行时会以
//     根绝对路径 /defense-assistant.css 自动 <link> 注入，必须部署在站点根
//  5. vue.global.prod.js 从本项目 node_modules 拷贝（内网友好不依赖 CDN；
//     版本与 frontend 的 vue 同 minor 对齐，见 package.json）
//
// node:fs 零第三方依赖。
import { copyFileSync, existsSync, mkdirSync, readdirSync, statSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const projectRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const frontendDist = resolve(projectRoot, '..', 'frontend', 'dist')
const assistantDir = join(projectRoot, 'public', 'assistant')
const publicRoot = join(projectRoot, 'public')

function fail(msg) {
  console.error(`[sync-assistant] ✗ ${msg}`)
  process.exit(1)
}

function fmt(bytes) {
  return bytes >= 1024 * 1024
    ? `${(bytes / 1024 / 1024).toFixed(2)} MB`
    : `${(bytes / 1024).toFixed(1)} KB`
}

// ---- 1. 前置检查 ----
const sdkJs = join(frontendDist, 'defense-assistant.js')
if (!existsSync(sdkJs)) {
  fail(
    `未找到 ${sdkJs}\n` +
      '  请先在 frontend 项目执行 UMD 库构建：\n' +
      '    cd frontend && npm run build -- --mode lib',
  )
}
const vueGlobal = join(projectRoot, 'node_modules', 'vue', 'dist', 'vue.global.prod.js')
if (!existsSync(vueGlobal)) {
  fail(
    `未找到 ${vueGlobal}\n` +
      '  请先在本项目执行 npm install（vue 运行时由宿主提供，版本与 frontend 同 minor 对齐）',
  )
}

// ---- 2~5. 同步 ----
mkdirSync(assistantDir, { recursive: true })
mkdirSync(publicRoot, { recursive: true })

// 2. SDK UMD bundle
copyFileSync(sdkJs, join(assistantDir, 'defense-assistant.js'))
console.log(`[sync-assistant] ✓ defense-assistant.js        ${fmt(statSync(sdkJs).size)}`)

// 3. 主样式：所有 defense-assistant*.css 按大小降序，最大者为主样式
const cssFiles = readdirSync(frontendDist)
  .filter((f) => /^defense-assistant\d*\.css$/.test(f))
  .map((f) => ({ name: f, size: statSync(join(frontendDist, f)).size }))
  .sort((a, b) => b.size - a.size)

if (cssFiles.length === 0) {
  fail(`在 ${frontendDist} 未找到任何 defense-assistant*.css —— 请确认 lib 构建产物完整`)
}

const [mainCss, ...smallCssList] = cssFiles
copyFileSync(join(frontendDist, mainCss.name), join(assistantDir, 'defense-assistant.css'))
console.log(
  `[sync-assistant] ✓ ${mainCss.name} → assistant/defense-assistant.css  ${fmt(mainCss.size)}（主样式）`,
)

// 4. hljs 小主题 → public 根（喂 SDK 自动注入的根绝对路径 link）
for (const small of smallCssList) {
  copyFileSync(join(frontendDist, small.name), join(publicRoot, small.name))
  console.log(`[sync-assistant] ✓ ${small.name} → public/ 根  ${fmt(small.size)}（hljs 主题）`)
}
if (smallCssList.length === 0) {
  console.warn('[sync-assistant] ⚠ 未发现 hljs 小主题 css（预期应有两个 ~1KB 文件）—— 代码高亮可能掉色')
}

// 5. vue 运行时（external 依赖，全局名 Vue）
copyFileSync(vueGlobal, join(assistantDir, 'vue.global.prod.js'))
console.log(`[sync-assistant] ✓ vue.global.prod.js          ${fmt(statSync(vueGlobal).size)}`)

console.log('[sync-assistant] 同步完成。')
