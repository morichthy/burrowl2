# docx-preview 阅读器

| 项 | 内容 |
|---|---|
| 来源 | [docx-preview](https://github.com/VolodymyrBaydalka/docxjs) |
| 版本 | 0.4.1（见 `frontend/package.json`） |
| 许可证 | Apache-2.0 |
| 显示的格式 | DOCX（连续展开，不分页） |
| 能力 | 连续流、按文字定位标注（text）、缩放（zoom） |
| 改动 | 不改库的源码，只用 `renderAsync`，渲染后修正（`render.ts` 串起来，原样显示页 `pages/Faithful.tsx` 共用）：<br>① `fixups.ts`：库给默认段落样式生成的选择器少了 span，正文落到文档默认字体字号（常见为等线 10.5 pt）上，改成正文样式的字体字号；标题编号（`p::before`）跟随段落样式的字体字号；不间断连字符（库渲染成 `<wbr>`，题注"图 1-1"显示成"图 11"）换回 U+2011。<br>② `math.ts`：库自己转写的 MathML 换成后端由 OMML 转写的 LaTeX（`/api/artifact/{id}/docx/math`，`services/omml.py` 的 `docx_math`）经 KaTeX 生成的 MathML，用 Word 的公式字体 Cambria Math 排版；行间公式按 Word 的对齐居中，Word 的公式编号（"公式#(1-1)"）排在右边距；按公式文字里的字母与数字依次核对，对不上的保留库的显示。<br>③ `fit.ts`：装不下表格或图片的纸加宽（库默认按纸宽裁掉超出部分），外层至少和最宽的纸一样宽；缩放给每节设 CSS zoom，"适合宽度"时比纸宽的节单独缩小到放得下，不需要左右拖动；原件页按栏宽缩小、不放大。表格内长串可就地断开（`docx.css`） |
| 已知限制 | 版式是浏览器排版的近似（分页、复杂表格可能与 Word 不同）；用偏移量定位的浮动图（不是左、右、居中对齐的）库按行内图片显示，位置可能与 Word 不同；页眉页脚、脚注里的公式不换（后端只读正文）；没装 Cambria Math 的机器用 STIX Two Math 等字体；要求逐页一致时在设置里把 Word 的默认阅读器换成"页面快照（PDF.js）"；段落按文字对应，抽取块与渲染元素对不上的段落不画标记 |
