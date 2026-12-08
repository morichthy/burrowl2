// docx-preview 把每节排成固定宽度（纸宽）、overflow: hidden 的 section。Word 里表格或图片常比版心宽，
// 甚至超出纸张（表格宽度按列宽相加、横向内容放在纵向页里），渲染后超出纸张的部分被裁掉，滚动也看不到。
// 这里在渲染完成后量一遍：内容比纸宽时把这一节的纸加宽到能装下它（右边保留原来的页边距）。
// 同时记下每节的纸宽（data-bw-paper）与加宽后的宽度（data-bw-width），缩放（zoomPages）按它们计算。
// 要在缩放之前（未设 zoom 时）调用。
export function widenPagesToContent(root: HTMLElement) {
  for (const section of Array.from(root.querySelectorAll<HTMLElement>("section.docx"))) {
    const box = section.getBoundingClientRect();
    if (!box.width) continue; // 未显示（宽度为 0）时量不出，保持原样
    let right = box.left;
    for (const el of Array.from(section.querySelectorAll<HTMLElement>("article table, article img, article svg"))) {
      right = Math.max(right, el.getBoundingClientRect().right);
    }
    const padRight = parseFloat(getComputedStyle(section).paddingRight) || 0;
    const need = Math.ceil(right - box.left + padRight);
    if (need > box.width + 1) section.style.width = `${need}px`;
    section.dataset.bwPaper = String(box.width);
    section.dataset.bwWidth = String(Math.max(need, box.width));
  }
}

// 缩放档位（与 PDF.js 的放大、缩小一档一致）
export const ZOOM_STEPS = [0.5, 0.67, 0.75, 0.8, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2, 2.5, 3];

// 按阅读器的缩放选项给每节设 CSS zoom（字号、图片、表格一起缩放，排版与 100% 时相同），返回缩放的百分比。
//   page-width 适合宽度：纸宽正好占满可见宽度（与 Word 的"页宽"一致）；page-fit 整页：一整页都能看到；
//   auto 自动：适合宽度，但不超过 125%；"75" 等数字：固定百分比。
// 按适合宽度类的选项缩放时，比纸宽的节（宽表格、横向内容）单独再缩小到放得下，不需要左右拖动；
// 固定百分比时所有节同一比例，放不下的部分横向滚动。max 是适合宽度类选项的上限（原件页嵌在页面里时用 1）。
export function zoomPages(root: HTMLElement, viewport: HTMLElement, mode: string, max = Infinity): number {
  const sections = Array.from(root.querySelectorAll<HTMLElement>("section.docx"));
  if (!sections.length || !viewport.clientWidth) return 100;
  const paper = Math.max(...sections.map((s) => Number(s.dataset.bwPaper) || s.offsetWidth));
  const wrapper = root.querySelector<HTMLElement>(".docx-wrapper");
  const pad = wrapper ? (parseFloat(getComputedStyle(wrapper).paddingLeft) || 0) + (parseFloat(getComputedStyle(wrapper).paddingRight) || 0) : 0;
  const avail = Math.max(160, viewport.clientWidth - pad - 24);
  const fitWidth = avail / paper;
  const fixed = /^\d+$/.test(mode);
  let base: number;
  if (fixed) base = Number(mode) / 100;
  else if (mode === "page-fit") base = Math.min(fitWidth, (viewport.clientHeight - 32) / (paper * Math.SQRT2));
  else if (mode === "auto") base = Math.min(fitWidth, 1.25);
  else base = fitWidth;
  if (!fixed) base = Math.min(base, max);
  base = Math.max(0.25, Math.min(base, 4));
  for (const s of sections) {
    const width = Number(s.dataset.bwWidth) || paper;
    s.style.setProperty("zoom", String(fixed ? base : Math.min(base, avail / width)));
  }
  return Math.round(base * 100);
}

// 放大、缩小一档：从当前百分比走到下一个档位
export function stepZoom(percent: number, dir: "in" | "out"): string {
  const now = percent / 100;
  const next = dir === "in" ? ZOOM_STEPS.find((z) => z > now + 0.005) : [...ZOOM_STEPS].reverse().find((z) => z < now - 0.005);
  return String(Math.round((next ?? now) * 100));
}
