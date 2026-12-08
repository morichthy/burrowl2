// docx-preview 阅读器（设计稿 03 D-09）：在浏览器里把 Word 文档排成 HTML，连续展开（不分页）。
// 标注方式 text：渲染出的段落与表格按文字依次对应到抽取的版式块（设计稿 02 D-08 实现修订），对上的元素加标记。
// 缩放（设计稿 03 D-21）：按阅读器的缩放选项给每节设 CSS zoom，默认"适合宽度"，宽表格所在的节单独缩小到放得下。
import { useEffect, useRef } from "react";
import type { Mark, ViewerProps } from "../../reader/contract";
import "./docx.css";
import { stepZoom, zoomPages } from "./fit";
import { renderDocx } from "./render";

const norm = (s: string) => s.replace(/\s+/g, "").slice(0, 40);

export default function DocxPreviewViewer(props: ViewerProps) {
  const { source, marks, marksVisible, highlight, options } = props;
  const box = useRef<HTMLDivElement>(null);
  const host = useRef<HTMLDivElement>(null);
  const zoomMode = useRef(options.zoom || "page-width");
  const percent = useRef(100);
  const style = useRef<HTMLDivElement>(null);
  const byKey = useRef(new Map<string, HTMLElement>());
  const live = useRef(props);
  live.current = props;

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const data = await source.bytes();
        if (cancelled || !host.current || !style.current) return;
        await renderDocx(data, host.current, style.current, { breakPages: false, math: source.docxMath, cancelled: () => cancelled });
        if (cancelled || !host.current) return;
        applyZoom();
        const elements = Array.from(host.current.querySelectorAll("article > p, article > table, article > div > p, article h1, article h2, article h3")) as HTMLElement[];
        const map = new Map<string, HTMLElement>();
        let cursor = 0;
        const ordered = [...live.current.marks].sort((a, b) => a.block - b.block);
        for (const m of ordered) {
          const key = norm(m.text);
          if (!key) continue;
          for (let j = cursor; j < elements.length; j++) {
            if (norm(elements[j].textContent ?? "").startsWith(key.slice(0, 20))) {
              elements[j].dataset.key = m.key;
              map.set(m.key, elements[j]);
              cursor = j + 1;
              break;
            }
          }
        }
        byKey.current = map;
        paint();
        live.current.onReady({ scrollTo, zoom });
        const anchor = live.current.marks.find((m) => m.state.anchor);
        if (anchor) scrollTo(anchor.key);
      } catch (e) {
        if (!cancelled) live.current.onError?.(String((e as Error)?.message ?? e));
      }
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [source.id]);

  const paint = () => {
    const { marks: list, marksVisible: visible, highlight: hl } = live.current;
    const state = new Map<string, Mark>(list.map((m) => [m.key, m]));
    for (const [key, el] of byKey.current) {
      const m = state.get(key);
      el.classList.toggle("bw-cited", !!(visible && m?.state.cited));
      el.classList.toggle("bw-read", !!(visible && !m?.state.cited && m?.state.read));
      el.classList.toggle("bw-low", !!(visible && m?.state.low));
      el.classList.toggle("bw-hover", key === hl);
    }
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(paint, [marks, marksVisible, highlight]);

  function applyZoom() {
    if (!host.current || !box.current) return;
    percent.current = zoomPages(host.current, box.current, zoomMode.current);
    live.current.onZoom?.(percent.current);
  }

  function zoom(z: string) {
    zoomMode.current = z === "in" || z === "out" ? stepZoom(percent.current, z) : z;
    applyZoom();
  }

  // 偏好里的缩放变了
  useEffect(() => {
    zoomMode.current = options.zoom || "page-width";
    applyZoom();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [options.zoom]);

  // 容器宽度变化（切换对照视图、收起侧栏、窗口缩放）后，按"适合宽度 / 整页 / 自动"重新计算
  useEffect(() => {
    const el = box.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    let last = el.clientWidth;
    const ro = new ResizeObserver(() => {
      if (Math.abs(el.clientWidth - last) < 4 || /^\d+$/.test(zoomMode.current)) return;
      last = el.clientWidth;
      applyZoom();
    });
    ro.observe(el);
    return () => ro.disconnect();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function scrollTo(key: string) {
    const el = byKey.current.get(key);
    if (!el) return;
    el.scrollIntoView({ block: "center" });
    el.classList.add("bw-flash");
    window.setTimeout(() => el.classList.remove("bw-flash"), 2400);
  }

  return (
    <div className="bw-docx" ref={box}>
      <div ref={style} />
      <div
        ref={host}
        onClick={(e) => {
          if (String(window.getSelection() ?? "").trim()) return;
          const el = (e.target as HTMLElement).closest("[data-key]") as HTMLElement | null;
          props.onMarkClick(el?.dataset.key ?? null);
        }}
        onMouseOver={(e) => props.onHover?.(((e.target as HTMLElement).closest("[data-key]") as HTMLElement | null)?.dataset.key ?? null)}
      />
    </div>
  );
}
