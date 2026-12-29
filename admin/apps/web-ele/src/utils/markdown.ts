import DOMPurify from 'dompurify';
import { marked } from 'marked';

// 链接强制新窗口打开：覆盖层/弹窗内点击不导航跳走整页（DOMPurify 全局
// hook，ReportDialog 等同一 sanitize 链路一并受益——正向副作用）
DOMPurify.addHook('afterSanitizeAttributes', (node) => {
  if ((node as Element).tagName === 'A') {
    node.setAttribute('target', '_blank');
    node.setAttribute('rel', 'noopener noreferrer');
  }
});

/**
 * markdown → 消毒 HTML：marked 解析 + DOMPurify 白名单消毒（LLM 输出可能
 * 携带 prompt 注入的 HTML/事件属性，渲染前必须过消毒防线）；marked 意外
 * 异常（极端输入）降级为转义纯文本，保证内容始终可见不白屏。
 */
export function renderMarkdown(md: string): string {
  if (!md) return '';
  try {
    return DOMPurify.sanitize(marked.parse(md, { async: false }) as string);
  } catch {
    return DOMPurify.sanitize(
      md.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('\n', '<br>'),
    );
  }
}
