// markdown 渲染：markdown-it + highlight.js
// 安全策略：禁用 html，强制 target=_blank rel=noopener
import MarkdownIt from 'markdown-it'
import hljs from 'highlight.js/lib/common'

let _md: MarkdownIt | null = null

function getMd(): MarkdownIt {
  if (!_md) {
    _md = new MarkdownIt({
      html: false,
      linkify: true,
      breaks: true,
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
    // 所有链接新窗口打开
    const defaultRender = _md.renderer.rules.link_open
      || ((tokens, idx, options, _env, self) => self.renderToken(tokens, idx, options))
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
  }
  return _md
}

export function renderMarkdown(text: string): string {
  if (!text) return ''
  return getMd().render(text)
}
