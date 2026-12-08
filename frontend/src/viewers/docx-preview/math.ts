// Word 公式的排版（设计稿 03 D-21）。docx-preview 自己把 OMML 转成 MathML，结构常有错（积分上下限、矩阵括号不随内容
// 伸长），行间公式不居中，Word 的公式编号（"公式#(1-1)"）原样显示成 #(1-1)。
// 这里按文档顺序把它渲染出的每个 <math> 换成：后端由 OMML 直接转写的 LaTeX（services/omml.py，有回归集）
// → KaTeX 生成的 MathML → 浏览器以 Word 的公式字体 Cambria Math 排版（没有这个字体时用 STIX Two Math 等）。
// 行间公式按 Word 的对齐方式居中，编号排在右边距。核对不上（文字不同）的公式保留库的显示，只换字体。
import type { DocxMathItem } from "../../reader/contract";
import "./math.css";

// 公式文字里的字母与数字：与后端 omml._key 一致（库渲染出的 <math> 的文字里多出的只有运算符、括号等符号）
export const mathKey = (s: string) => Array.from(s).filter((c) => /[\p{L}\p{N}]/u.test(c)).join("");

type Katex = { renderToString: (tex: string, opts: object) => string };

function toMathML(katex: Katex, tex: string, display: boolean): Element | null {
  let html: string;
  try {
    html = katex.renderToString(tex, { output: "mathml", displayMode: display, throwOnError: true, strict: "ignore" });
  } catch {
    return null; // KaTeX 不认识的写法：保留库的显示
  }
  const t = document.createElement("template");
  t.innerHTML = html;
  // 去掉 LaTeX 源码注释：否则它会混进选中复制、查找的文字
  for (const a of Array.from(t.content.querySelectorAll("annotation"))) a.remove();
  return t.content.querySelector("math");
}

function build(katex: Katex, item: DocxMathItem, fontSize: string): HTMLElement | null {
  const wrap = document.createElement("span");
  wrap.style.fontSize = fontSize;
  if (!item.display) {
    const m = toMathML(katex, item.rows[0]?.latex ?? "", false);
    if (!m) return null;
    wrap.className = "bw-omath";
    wrap.append(m);
    return wrap;
  }
  wrap.className = `bw-omath-display bw-jc-${item.jc ?? "center"}`;
  for (const row of item.rows) {
    const m = toMathML(katex, row.latex, true);
    if (!m) return null;
    const line = document.createElement("span");
    line.className = "bw-eq-row";
    const eq = document.createElement("span");
    eq.className = "bw-eq";
    eq.append(m);
    const no = document.createElement("span");
    no.className = "bw-eq-no";
    const n = row.number ? toMathML(katex, row.number, false) : null;
    if (n) no.append(n);
    line.append(document.createElement("span"), eq, no);
    wrap.append(line);
  }
  return wrap;
}

// root 里渲染好的文档；items 为空（后端取不到、不是 Word）时只换字体。返回换掉的条数。
export async function typesetMath(root: HTMLElement, items: DocxMathItem[]): Promise<number> {
  const els = Array.from(root.querySelectorAll("article math"));
  for (const el of els) el.classList.add("bw-omath-lib");
  if (!els.length || !items.length) return 0;
  const katex = ((await import("katex")) as unknown as { default: Katex }).default;
  let next = 0;
  let replaced = 0;
  for (const el of els) {
    const key = mathKey(el.textContent ?? "");
    // 依次对应；库漏渲染或多渲染（文本框、域代码里的公式）时向后找几条
    let j = next;
    while (j < items.length && j < next + 4 && items[j].key !== key) j++;
    if (j >= items.length || items[j].key !== key) continue;
    next = j + 1;
    const node = build(katex, items[j], getComputedStyle(el).fontSize);
    if (!node) continue;
    el.replaceWith(node);
    replaced++;
  }
  return replaced;
}
