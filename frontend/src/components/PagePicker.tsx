import type { PDFDocumentProxy } from 'pdfjs-dist';
import { pagesFromText, textFromPages } from '../tools/catalog';
import { PageThumb } from './PageThumb';

interface Props {
  doc: PDFDocumentProxy | null;
  total: number;
  value: string;
  onChange: (value: string) => void;
  /** What a chosen page looks like: kept, or crossed out. */
  tone?: 'keep' | 'remove';
  rotate?: number;
}

/** Pages as thumbnails. The text field beside it holds the same choice. */
export function PagePicker({ doc, total, value, onChange, tone = 'keep', rotate = 0 }: Props) {
  const chosen = pagesFromText(value, total);
  const toggle = (page: number) => {
    const next = new Set(chosen);
    if (!next.delete(page)) next.add(page);
    onChange(textFromPages(next));
  };

  return (
    <div className="thumbs">
      {Array.from({ length: total }, (_, index) => index + 1).map((page) => {
        const on = chosen.has(page);
        // With nothing chosen, tools that turn pages act on all of them.
        const turned = on || (chosen.size === 0 && rotate !== 0);
        return (
          <button
            key={page}
            type="button"
            className={`thumb${on ? ` thumb--${tone}` : ''}`}
            aria-pressed={on}
            aria-label={`Page ${page}`}
            onClick={() => toggle(page)}
          >
            <span className="thumb__frame">
              {doc && <PageThumb doc={doc} page={page} rotate={turned ? rotate : 0} />}
            </span>
            <span className="thumb__number">{page}</span>
          </button>
        );
      })}
    </div>
  );
}
