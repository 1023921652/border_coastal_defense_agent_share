// 文档解析预览专用 markdown 渲染器
// 与 useMarkdown.ts 区别：
// - useMarkdown.ts：聊天消息用，html: false（安全策略，禁 HTML 输入）
// - useDocumentMarkdown.ts（本文件）：MinerU 解析输出用，html: true
//   （MinerU 输出的 .md 含 <table> HTML 标签，需要允许 HTML 才能正确渲染表格）
//
// 安全约定：
// - 本渲染器**仅**用于 DocumentDialog 内的 MinerU 后端输出（可信源，非用户输入）
// - 不要给聊天消息、用户输入文本使用
// - 链接强制 target=_blank rel=noopener noreferrer（与 useMarkdown.ts 一致）
import MarkdownIt from 'markdown-it'
import hljs from 'highlight.js/lib/common'

let _md: MarkdownIt | null = null

function getMd(): MarkdownIt {
  if (_md) return _md
  _md = new MarkdownIt({
    html: true, // ← 关键差异：允许 HTML（信任 MinerU 后端输出）
    linkify: true,
    breaks: false, // MinerU md 已含换行控制，不强制 break
    highlight(str: string, lang: string): string {
      if (lang && hljs.getLanguage(lang)) {
        try {
          return (
            '<pre class="hljs"><code>' +
            hljs.highlight(str, { language: lang, ignoreIllegals: true }).value +
            '</code></pre>'
          )
        } catch {
          // fallback
        }
      }
      return '<pre class="hljs"><code>' + _md!.utils.escapeHtml(str) + '</code></pre>'
    },
  })
  // 所有链接新窗口打开（与 useMarkdown.ts 安全约定一致）
  const defaultRender =
    _md.renderer.rules.link_open ||
    ((tokens, idx, options, _env, self) => self.renderToken(tokens, idx, options))
  _md.renderer.rules.link_open = (tokens, idx, options, env, self) => {
    const targetIndex = tokens[idx].attrIndex('target')
    if (targetIndex < 0) {
      tokens[idx].attrPush(['target', '_blank'])
      tokens[idx].attrPush(['rel', 'noopener noreferrer'])
    } else {
      tokens[idx].attrs![targetIndex][1] = '_blank'
    }
    return defaultRender(tokens, idx, options, env, self)
  }
  return _md
}

export function renderDocumentMarkdown(text: string): string {
  if (!text) return ''
  return getMd().render(text)
}
