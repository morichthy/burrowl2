import { describe, expect, it } from "vitest";
import { groupLines, locateLine, type PdfPageLines } from "./locate";

describe("locateLine", () => {
  const pages: PdfPageLines[] = [
    { page: 1, lines: [{ text: "目 录", y: 0.1 }, { text: "第1章 绪论..........1", y: 0.2 }, { text: "1.1 小结 ......3", y: 0.3 }] },
    { page: 2, lines: [{ text: "第1章  绪论", y: 0.12 }, { text: "本章讨论绪论的写法。", y: 0.3 }, { text: "1.1 小结", y: 0.8 }] },
    { page: 3, lines: [{ text: "2.1 小结", y: 0.4 }] },
  ];

  it("跳过目录页，认整行（行首可多编号）", () => {
    expect(locateLine(pages, "绪论")).toEqual({ page: 2, y: 0.12 });
  });

  it("同名标题按先后对应", () => {
    expect(locateLine(pages, "小结", 0)).toEqual({ page: 2, y: 0.8 });
    expect(locateLine(pages, "小结", 1)).toEqual({ page: 3, y: 0.4 });
    expect(locateLine(pages, "小结", 5)).toEqual({ page: 3, y: 0.4 });
  });

  it("没有整行时退回行内第一次出现；太短或找不到返回 null", () => {
    expect(locateLine(pages, "绪论的写法")).toEqual({ page: 2, y: 0.3 });
    expect(locateLine(pages, "x")).toBeNull();
    expect(locateLine(pages, "不存在的标题")).toBeNull();
  });
});

describe("groupLines", () => {
  it("同一基线的文字项按 x 拼成一行", () => {
    const lines = groupLines([
      { str: "绪论", x: 0.3, y: 0.2 },
      { str: "第1章 ", x: 0.1, y: 0.2011 },
      { str: "正文", x: 0.1, y: 0.25 },
      { str: " ", x: 0.5, y: 0.25 },
    ]);
    expect(lines.map((l) => l.text)).toEqual(["第1章 绪论", "正文"]);
  });
});
