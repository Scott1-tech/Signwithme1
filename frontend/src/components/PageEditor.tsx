import { useEffect, useRef, useState, type ReactNode } from 'react';
import type { PDFDocumentProxy } from 'pdfjs-dist';

export type ItemKind =
  | 'text' | 'image' | 'check' | 'cross' | 'box' | 'highlight' | 'redact'
  | 'field-text' | 'field-multiline' | 'field-checkbox' | 'field-dropdown';

/** Positions are PDF points from the top left of the page as displayed: the
 *  same space the server works in, so nothing is converted on the way. */
export interface EditorItem {
  key: string;
  page: number;
  kind: ItemKind;
  x: number;
  y: number;
  w: number;
  h: number;
  text?: string;
  size?: number;
  color?: string;
  bold?: boolean;
  src?: string;
  name?: string;
  options?: string;
  required?: boolean;
}

export type Stamp = Omit<EditorItem, 'key' | 'page' | 'x' | 'y'>;

interface Props {
  doc: PDFDocumentProxy;
  page: number;
  onPage: (page: number) => void;
  items: EditorItem[];
  onItems: (items: EditorItem[]) => void;
  selected: string | null;
  onSelect: (key: string | null) => void;
  /** What the next click or drag on the page will place. */
  stamp: Stamp | null;
  /** Called once it is placed, so a one-off stamp can be put away. */
  onPlaced: () => void;
  /** Drawn beneath the items: the document's own form fields. */
  layer?: (page: number, scale: number) => ReactNode;
}

const FONT = 'Helvetica, Arial, sans-serif';
let counter = 0;
export const newKey = () => `item-${(counter += 1)}`;

let ruler: CanvasRenderingContext2D | null = null;
export function measureText(text: string, size: number, bold?: boolean) {
  ruler ??= document.createElement('canvas').getContext('2d');
  const lines = text.split('\n');
  if (ruler) ruler.font = `${bold ? 'bold ' : ''}${size}px ${FONT}`;
  const width = Math.max(...lines.map((line) => ruler?.measureText(line).width ?? line.length * size * 0.5));
  return { w: Math.max(width + size * 0.6, size * 2), h: lines.length * size * 1.2 };
}

const clamp = (value: number, low: number, high: number) => Math.min(Math.max(value, low), Math.max(low, high));

export function PageEditor(props: Props) {
  const { doc, page, onPage, items, onItems, selected, onSelect, stamp, onPlaced, layer } = props;
  const frameRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [size, setSize] = useState({ width: 0, height: 0, scale: 1 });
  const [zoom, setZoom] = useState(1);
  const [draft, setDraft] = useState<{ x: number; y: number; w: number; h: number } | null>(null);

  useEffect(() => {
    let cancelled = false;
    let render: { cancel: () => void } | null = null;
    const draw = async () => {
      const frame = frameRef.current;
      const canvas = canvasRef.current;
      if (!frame || !canvas) return;
      const source = await doc.getPage(page);
      if (cancelled) return;
      const natural = source.getViewport({ scale: 1 });
      const scale = clamp((frame.clientWidth - 2) / natural.width, 0.3, 1.6) * zoom;
      setSize({ width: natural.width, height: natural.height, scale });
      const ratio = Math.min(window.devicePixelRatio || 1, 2);
      const viewport = source.getViewport({ scale: scale * ratio });
      render?.cancel();
      canvas.width = Math.floor(viewport.width);
      canvas.height = Math.floor(viewport.height);
      const context = canvas.getContext('2d');
      if (!context) return;
      const task = source.render({ canvasContext: context, viewport });
      render = task;
      await task.promise.catch(() => undefined);
    };
    void draw();
    const redraw = () => void draw();
    window.addEventListener('resize', redraw);
    return () => {
      cancelled = true;
      render?.cancel();
      window.removeEventListener('resize', redraw);
    };
  }, [doc, page, zoom]);

  const { scale } = size;
  const patch = (key: string, change: Partial<EditorItem>) =>
    onItems(items.map((item) => (item.key === key ? { ...item, ...change } : item)));
  const remove = (key: string) => {
    onItems(items.filter((item) => item.key !== key));
    onSelect(null);
  };

  /** Follow the pointer until it is released. Distances are in points. */
  const track = (event: React.PointerEvent, move: (dx: number, dy: number) => void, done?: () => void) => {
    event.preventDefault();
    event.stopPropagation();
    const start = { x: event.clientX, y: event.clientY };
    const onMove = (next: PointerEvent) => move((next.clientX - start.x) / scale, (next.clientY - start.y) / scale);
    const onUp = () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      window.removeEventListener('pointercancel', onUp);
      done?.();
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onUp);
  };

  const place = (event: React.PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    if (!stamp) {
      onSelect(null);
      return;
    }
    const rect = event.currentTarget.getBoundingClientRect();
    const x = (event.clientX - rect.left) / scale;
    const y = (event.clientY - rect.top) / scale;
    const sized = stamp.kind !== 'text';
    let area = { x, y, w: 0, h: 0 };
    track(
      event,
      (dx, dy) => {
        if (!sized) return;
        const endX = clamp(x + dx, 0, size.width);
        const endY = clamp(y + dy, 0, size.height);
        area = { x: Math.min(x, endX), y: Math.min(y, endY), w: Math.abs(endX - x), h: Math.abs(endY - y) };
        setDraft(area);
      },
      () => {
        setDraft(null);
        // A click, rather than a drag, places it at its usual size.
        const drawn = area.w > 6 && area.h > 6;
        const w = drawn ? area.w : stamp.w;
        const h = drawn ? (stamp.src ? (area.w * stamp.h) / stamp.w : area.h) : stamp.h;
        const item: EditorItem = {
          ...stamp,
          key: newKey(),
          page,
          x: drawn ? area.x : clamp(x - (sized ? w / 2 : 0), 0, size.width - w),
          y: drawn ? area.y : clamp(y - h / 2, 0, size.height - h),
          w,
          h,
        };
        onItems([...items, item]);
        onSelect(item.key);
        onPlaced();
      },
    );
  };

  const shown = items.filter((item) => item.page === page);
  const others = items.length - shown.length;

  return (
    <div className="editor" ref={frameRef}>
      <div className="pdf-toolbar">
        <button type="button" disabled={page <= 1} onClick={() => onPage(page - 1)}>‹ Prev</button>
        <span className="pdf-toolbar__page">Page {page} of {doc.numPages}</span>
        <button type="button" disabled={page >= doc.numPages} onClick={() => onPage(page + 1)}>Next ›</button>
        {others > 0 && <span className="hint">{others} on other pages</span>}
        <span className="pdf-toolbar__spacer" />
        <button type="button" aria-label="Zoom out" disabled={zoom <= 1} onClick={() => setZoom(zoom - 0.5)}>−</button>
        <span className="pdf-toolbar__zoom">{Math.round(zoom * 100)}%</span>
        <button type="button" aria-label="Zoom in" disabled={zoom >= 3} onClick={() => setZoom(zoom + 0.5)}>+</button>
      </div>
      <div className="editor__scroll">
      <div
        className={`editor__page${stamp ? ' editor__page--placing' : ''}`}
        style={{ width: size.width * scale, height: size.height * scale }}
        onPointerDown={place}
      >
        <canvas ref={canvasRef} className="editor__canvas" />
        {!stamp && layer?.(page, scale)}
        {shown.map((item) => {
          const on = item.key === selected;
          return (
            <div
              key={item.key}
              className={`placed placed--${item.kind}${on ? ' placed--on' : ''}`}
              style={{ left: item.x * scale, top: item.y * scale, width: item.w * scale, height: item.h * scale }}
              tabIndex={0}
              role="group"
              aria-label={`${labelOf(item)} on page ${page}`}
              onFocus={() => onSelect(item.key)}
              onKeyDown={(event) => {
                if (event.target !== event.currentTarget) return;
                const step = event.shiftKey ? 10 : 1;
                const by = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[event.key];
                if (by) patch(item.key, { x: item.x + by[0], y: item.y + by[1] });
                else if (event.key === 'Delete' || event.key === 'Backspace') remove(item.key);
                else return;
                event.preventDefault();
              }}
              onPointerDown={(event) => {
                event.currentTarget.focus();
                track(event, (dx, dy) =>
                  patch(item.key, {
                    x: clamp(item.x + dx, 0, size.width - item.w),
                    y: clamp(item.y + dy, 0, size.height - item.h),
                  }),
                );
              }}
            >
              <ItemFace item={item} scale={scale} editing={on} onText={(text) => patch(item.key, { text, ...measureText(text, item.size ?? 12, item.bold) })} />
              {on && (
                <>
                  <button
                    type="button"
                    className="placed__remove"
                    aria-label={`Remove ${labelOf(item)}`}
                    onPointerDown={(event) => event.stopPropagation()}
                    onClick={() => remove(item.key)}
                  >
                    ✕
                  </button>
                  {item.kind === 'text' ? (
                    <span className="placed__grip" title="Drag to move">✥</span>
                  ) : (
                    <span
                      className="placed__resize"
                      title="Drag to resize"
                      onPointerDown={(event) =>
                        track(event, (dx, dy) => {
                          const w = clamp(item.w + dx, 6, size.width - item.x);
                          const h = item.src ? (w * item.h) / item.w : clamp(item.h + dy, 6, size.height - item.y);
                          patch(item.key, { w, h });
                        })
                      }
                    />
                  )}
                </>
              )}
            </div>
          );
        })}
        {draft && (
          <div className="editor__draft" style={{ left: draft.x * scale, top: draft.y * scale, width: draft.w * scale, height: draft.h * scale }} />
        )}
      </div>
      </div>
    </div>
  );
}

function labelOf(item: EditorItem): string {
  if (item.name) return item.name;
  return { text: 'Text', image: 'Picture', check: 'Tick', cross: 'Cross', box: 'Box', highlight: 'Highlight', redact: 'Redaction' }[item.kind as string] ?? 'Field';
}

function ItemFace({ item, scale, editing, onText }: { item: EditorItem; scale: number; editing: boolean; onText: (text: string) => void }) {
  const areaRef = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    // Newly placed text is ready to type into; text that is there already is
    // only being moved.
    if (editing && !item.text) areaRef.current?.focus();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editing]);

  if (item.kind === 'text') {
    const style = {
      font: `${item.bold ? 'bold ' : ''}${(item.size ?? 12) * scale}px/1.2 ${FONT}`,
      color: item.color,
    };
    return editing ? (
      <textarea
        ref={areaRef}
        className="placed__text"
        style={style}
        value={item.text}
        placeholder="Type here"
        aria-label="Text"
        onPointerDown={(event) => event.stopPropagation()}
        onChange={(event) => onText(event.target.value)}
      />
    ) : (
      <span className="placed__text" style={style}>{item.text}</span>
    );
  }
  if (item.src) return <img src={item.src} alt="" draggable={false} />;
  if (item.kind === 'check' || item.kind === 'cross') {
    const path = item.kind === 'check' ? 'M15 50 L40 80 L88 15' : 'M18 18 L82 82 M18 82 L82 18';
    return (
      <svg viewBox="0 0 100 100" aria-hidden="true">
        <path d={path} fill="none" stroke={item.color} strokeWidth="12" strokeLinecap="round" />
      </svg>
    );
  }
  if (item.kind === 'highlight') return <span className="placed__fill" style={{ background: item.color, opacity: 0.35 }} />;
  if (item.kind === 'box') return <span className="placed__fill" style={{ border: `${1.5 * scale}px solid ${item.color}` }} />;
  if (item.kind.startsWith('field-')) return <span className="placed__name">{item.name}{item.required ? ' *' : ''}</span>;
  return null;
}
