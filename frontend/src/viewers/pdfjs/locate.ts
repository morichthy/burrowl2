// 按文字在 PDF 里定位没有页内位置的块（Word 快照的标题）：Word 的块没有页码与框，目录点了要能跳到快照里的那一行。
// 只认"整行就是这段文字"的行（前面可以多一个编号），所以 Word 自己的目录页（标题后面跟着页码）和正文里顺带提到的不算。
// 同名的标题（每章的"小结"）按出现的先后对应。

export type PdfLine = { text: string; y: number }; // y：行在页内自上而下的位置（0–1）
export type PdfPageLines = { page: number; lines: PdfLine[] };

export const normText = (s: string): string => s.replace(/[\s 　]+/g, "").toLowerCase();

const PREFIX_MAX = 12; // 行首允许多出的编号（"第1章"、"1.2.3"）

/** 把 PDF.js getTextContent 的文字项按基线分成行。item：{str, x, y}，y 是自上而下的位置（0–1）。 */
export function groupLines(items: { str: string; x: number; y: number }[], tolerance = 0.004): PdfLine[] {
  const sorted = items.filter((i) => i.str.trim()).sort((a, b) => a.y - b.y || a.x - b.x);
  const lines: { y: number; parts: { x: number; str: string }[] }[] = [];
  for (const it of sorted) {
    const last = lines[lines.length - 1];
    if (last && Math.abs(last.y - it.y) <= tolerance) last.parts.push(it);
    else lines.push({ y: it.y, parts: [it] });
  }
  return lines.map((l) => ({ y: l.y, text: l.parts.sort((a, b) => a.x - b.x).map((p) => p.str).join("") }));
}

/** 第 occurrence 次（从 0 起）整行出现 text 的位置；没有整行匹配时退回第一次在行内出现的位置。 */
export function locateLine(pages: PdfPageLines[], text: string, occurrence = 0): { page: number; y: number } | null {
  const needle = normText(text);
  if (needle.length < 2) return null;
  const whole: { page: number; y: number }[] = [];
  let loose: { page: number; y: number } | null = null;
  for (const p of pages) {
    for (const l of p.lines) {
      const line = normText(l.text);
      if (line.endsWith(needle) && line.length - needle.length <= PREFIX_MAX) whole.push({ page: p.page, y: l.y });
      else if (!loose && line.includes(needle)) loose = { page: p.page, y: l.y };
    }
  }
  return whole[Math.min(occurrence, whole.length - 1)] ?? loose;
}
