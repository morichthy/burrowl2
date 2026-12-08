// docx-preview 0.4.1 渲染结果与 Word 不一致、又不必改库源码就能修正的地方（渲染完成后调用）。

// ① 默认段落样式（"正文"）的字体、字号只加到了 p 上：库生成的选择器是 `.docx p, p.docx_a span`，
//   逗号前一半少了 span，正文里的 span 于是落到文档默认值（常见为等线 10.5 pt）上，和 Word 里的宋体 / Times 小四不同。
//   改成 `.docx :where(p) span, p.docx_a span`：:where 不增加优先级，字符样式、标题样式照样能覆盖它。
// ② 列表编号（"第1章"、"1.1"）是 p::before，库只把段落样式的字体字号加到 span 上，编号于是用正文的字体字号；
//   Word 的编号跟随段落标记的格式（即段落样式）。把段落样式里给 span 的规则同样给 ::before；
//   编号级别自己的格式（numbering 样式表排在后面、优先级相同）仍然覆盖它。
export function fixStyles(styleHost: HTMLElement) {
  for (const el of Array.from(styleHost.querySelectorAll("style"))) {
    const css = el.textContent ?? "";
    if (!/ span \{/.test(css)) continue;
    const fixed = css
      .replace(/^\.([\w-]+) (p|table), \2\.([\w-]+) (span|td) \{/gm, (_all, root, target, cls, sub) =>
        target === "p"
          ? `.${root} :where(p) span, .${root} :where(p)::before, p.${cls} span, p.${cls}::before {`
          : `.${root} :where(${target}) ${sub}, ${target}.${cls} ${sub} {`,
      )
      .replace(/^p\.([\w-]+) span \{/gm, (_all, cls) => `p.${cls} span, p.${cls}::before {`);
    if (fixed !== css) el.textContent = fixed;
  }
}

// ③ 不间断连字符（w:noBreakHyphen）被库渲染成 <wbr>（不显示）：带章节号的题注"图 1-1"显示成"图 11"。
//   换回不间断连字符 U+2011。
export function fixHyphens(root: HTMLElement) {
  for (const el of Array.from(root.querySelectorAll("article wbr"))) el.replaceWith("‑");
}
