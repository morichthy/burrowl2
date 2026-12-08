// docx-preview 渲染修正（设计稿 03 D-21）：样式选择器、不间断连字符、缩放档位、公式核对用的 key
import { describe, expect, it } from "vitest";
import { stepZoom } from "./fit";
import { fixHyphens, fixStyles } from "./fixups";
import { mathKey } from "./math";

describe("fixStyles", () => {
  it("默认段落样式的字体字号加到正文的 span 与编号上，段落样式的也加到编号上", () => {
    const host = document.createElement("div");
    const style = document.createElement("style");
    style.textContent = [
      ".docx span {\n  font-family: var(--docx-minorHAnsi-font);\n}",
      ".docx p, p.docx_a {\n  line-height: 1.50;\n}",
      ".docx p, p.docx_a span {\n  font-family: 'Times New Roman', 宋体;\n  font-size: 12.00pt;\n}",
      "p.docx_1 span {\n  font-weight: bold;\n}",
      "span.docx_10 {\n  font-weight: bold;\n}",
      ".docx table, table.docx_a3 td {\n  padding: 0;\n}",
    ].join("\n");
    host.append(style);
    fixStyles(host);
    const css = style.textContent ?? "";
    expect(css).toContain(".docx :where(p) span, .docx :where(p)::before, p.docx_a span, p.docx_a::before {");
    expect(css).toContain("p.docx_1 span, p.docx_1::before {");
    expect(css).toContain(".docx p, p.docx_a {"); // 段落级的规则不变
    expect(css).toContain("span.docx_10 {"); // 字符样式不变
    expect(css).toContain(".docx :where(table) td, table.docx_a3 td {");
  });
});

describe("fixHyphens", () => {
  it("题注里的不间断连字符（库渲染成 <wbr>）换回 U+2011", () => {
    const root = document.createElement("div");
    root.innerHTML = "<article><p><span>图 </span><span>1</span><wbr><span>1</span></p></article>";
    fixHyphens(root);
    expect(root.textContent).toBe("图 1‑1");
  });
});

describe("stepZoom", () => {
  it("放大、缩小走到下一档", () => {
    expect(stepZoom(83, "in")).toBe("90");
    expect(stepZoom(83, "out")).toBe("80");
    expect(stepZoom(100, "in")).toBe("110");
    expect(stepZoom(300, "in")).toBe("300");
  });
});

describe("mathKey", () => {
  it("只留字母与数字（与后端 omml._key 一致）", () => {
    expect(mathKey("x=−b±√b2−4ac2a(1−1)")).toBe("xbb24ac2a11"); // 与 numbered-equations.docx 第一条的后端 key 相同
    expect(mathKey("∫0∞e−x2dx=√π2")).toBe("0ex2dxπ2");
  });
});
