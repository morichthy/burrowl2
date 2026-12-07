// docx-preview 把每节排成固定宽度（纸宽）、overflow: hidden 的 section。Word 里表格或图片常比版心宽，
// 甚至超出纸张（表格宽度按列宽相加、横向内容放在纵向页里），渲染后超出纸张的部分被裁掉，滚动也看不到。
// 这里在渲染完成后量一遍：内容比纸宽时把这一节的纸加宽到能装下它（右边保留原来的页边距）。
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
  }
}
