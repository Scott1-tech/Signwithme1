import { useState } from 'react';
import type { PDFDocumentProxy } from 'pdfjs-dist';
import { PageThumb } from './PageThumb';

export interface PlacedPage {
  key: string;
  page: number;
  rotate: number;
}

interface Props {
  doc: PDFDocumentProxy | null;
  pages: PlacedPage[];
  onChange: (pages: PlacedPage[]) => void;
}

let copies = 0;

export function PageOrganizer({ doc, pages, onChange }: Props) {
  const [dragging, setDragging] = useState<number | null>(null);
  const [over, setOver] = useState<number | null>(null);

  const move = (from: number, to: number) => {
    if (to < 0 || to >= pages.length || from === to) return;
    const next = [...pages];
    next.splice(to, 0, ...next.splice(from, 1));
    onChange(next);
  };

  return (
    <div className="thumbs">
      {pages.map((item, index) => (
        <div
          key={item.key}
          className={`thumb thumb--movable${over === index && dragging !== null ? ' thumb--over' : ''}`}
          draggable
          onDragStart={(event) => {
            event.dataTransfer.effectAllowed = 'move';
            event.dataTransfer.setData('text/plain', String(index));
            setDragging(index);
          }}
          onDragOver={(event) => {
            if (dragging === null) return;
            event.preventDefault();
            setOver(index);
          }}
          onDrop={(event) => {
            event.preventDefault();
            if (dragging !== null) move(dragging, index);
            setDragging(null);
            setOver(null);
          }}
          onDragEnd={() => {
            setDragging(null);
            setOver(null);
          }}
        >
          <span className="thumb__frame">
            {doc && <PageThumb doc={doc} page={item.page} rotate={item.rotate} />}
          </span>
          <span className="thumb__number">Page {item.page}</span>
          <span className="thumb__tools">
            <button type="button" title="Move earlier" aria-label={`Move page ${item.page} earlier`} disabled={index === 0} onClick={() => move(index, index - 1)}>←</button>
            <button type="button" title="Turn right" aria-label={`Turn page ${item.page} right`}
              onClick={() => onChange(pages.map((p, i) => (i === index ? { ...p, rotate: (p.rotate + 90) % 360 } : p)))}>↻</button>
            <button type="button" title="Copy" aria-label={`Copy page ${item.page}`}
              onClick={() => onChange([...pages.slice(0, index + 1), { ...item, key: `copy-${(copies += 1)}` }, ...pages.slice(index + 1)])}>⧉</button>
            <button type="button" title="Remove" aria-label={`Remove page ${item.page}`} disabled={pages.length === 1}
              onClick={() => onChange(pages.filter((_, i) => i !== index))}>✕</button>
            <button type="button" title="Move later" aria-label={`Move page ${item.page} later`} disabled={index === pages.length - 1} onClick={() => move(index, index + 1)}>→</button>
          </span>
        </div>
      ))}
    </div>
  );
}
