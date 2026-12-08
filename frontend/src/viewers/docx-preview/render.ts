// 把 Word 文档排成 HTML（阅读模式的 docx-preview 阅读器与原件页的原样显示共用）：
// docx-preview 渲染 → 修正与 Word 不一致的样式和连字符（fixups.ts）→ 公式换成按 LaTeX 排版（math.ts）
// → 把装不下内容的纸加宽并记下宽度（fit.ts，之后用 zoomPages 缩放）。
import type { DocxMathItem } from "../../reader/contract";
import { widenPagesToContent } from "./fit";
import { fixHyphens, fixStyles } from "./fixups";
import { typesetMath } from "./math";

export async function renderDocx(
  data: ArrayBuffer,
  host: HTMLElement,
  styleHost: HTMLElement,
  opts: { breakPages: boolean; math?: () => Promise<DocxMathItem[]>; cancelled?: () => boolean },
) {
  const math = (opts.math?.() ?? Promise.resolve([])).catch(() => [] as DocxMathItem[]); // 与渲染同时取
  const { renderAsync } = await import("docx-preview");
  await renderAsync(new Blob([data]), host, styleHost, {
    inWrapper: true,
    breakPages: opts.breakPages,
    renderComments: false,
    renderChanges: false,
  });
  if (opts.cancelled?.()) return;
  fixStyles(styleHost);
  fixHyphens(host);
  await typesetMath(host, await math);
  if (opts.cancelled?.()) return;
  widenPagesToContent(host);
}
