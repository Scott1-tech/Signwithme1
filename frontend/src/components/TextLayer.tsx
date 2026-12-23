import { useEffect, useRef, useState } from 'react';
import { toolsApi, type TextLine } from '../api/tools';

export interface TextChange {
  page: number;
  index: number;
  old: string;
  new: string;
}

export type TextChanges = Record<string, TextChange>;

interface Props {
  file: File;
  page: number;
  scale: number;
  changes: TextChanges;
  onChanges: (changes: TextChanges) => void;
  onError: (message: string) => void;
}

const FAMILIES = {
  serif: '"Liberation Serif", "Times New Roman", Times, serif',
  sans: '"Liberation Sans", Arial, Helvetica, sans-serif',
  mono: '"Liberation Mono", "Courier New", Courier, monospace',
};

/** Lines already read, so turning back to a page does not read it again. */
const read = new WeakMap<File, Map<number, { lines: TextLine[]; scan: boolean }>>();

const SCAN_NOTE = 'This page is a scan, read by the computer. Check the words, and check the result: changed words are typed over the picture.';

/** The document's own words, as lines that can be clicked and retyped. */
export function TextLayer({ file, page, scale, changes, onChanges, onError }: Props) {
  const [lines, setLines] = useState<TextLine[]>([]);
  const [open, setOpen] = useState<number | null>(null);
  const [reading, setReading] = useState(false);

  useEffect(() => {
    setOpen(null);
    const pages = read.get(file) ?? new Map<number, { lines: TextLine[]; scan: boolean }>();
    read.set(file, pages);
    const known = pages.get(page);
    setLines(known?.lines ?? []);
    setReading(!known);
    onError(known?.scan ? SCAN_NOTE : '');
    if (known) return;
    let cancelled = false;
    toolsApi
      .text(file, page)
      .then((found) => {
        pages.set(page, found);
        if (cancelled) return;
        setLines(found.lines);
        if (found.lines.length === 0) onError('No words that can be changed were found on this page.');
        else if (found.scan) onError(SCAN_NOTE);
      })
      .catch((cause) => !cancelled && onError(cause instanceof Error ? cause.message : 'The text could not be read'))
      .finally(() => !cancelled && setReading(false));
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [file, page]);

  return (
    <>
      {reading && <span className="text-reading" role="status">Reading the words…</span>}
      {lines.map((line) => {
        const key = `${page}:${line.index}`;
        const change = changes[key];
        const set = (text: string) => {
          const next = { ...changes };
          if (text === line.text) delete next[key];
          else next[key] = { page, index: line.index, old: line.text, new: text };
          onChanges(next);
        };
        return (
          <Line
            key={key}
            line={line}
            scale={scale}
            text={change?.new ?? line.text}
            changed={Boolean(change)}
            open={open === line.index}
            onOpen={() => setOpen(line.index)}
            onClose={() => setOpen((current) => (current === line.index ? null : current))}
            onText={set}
          />
        );
      })}
    </>
  );
}

interface LineProps {
  line: TextLine;
  scale: number;
  text: string;
  changed: boolean;
  open: boolean;
  onOpen: () => void;
  onClose: () => void;
  onText: (text: string) => void;
}

function Line({ line, scale, text, changed, open, onOpen, onClose, onText }: LineProps) {
  const ref = useRef<HTMLButtonElement>(null);
  const [paper, setPaper] = useState('#ffffff');
  const visible = open || changed;
  const font = `${line.italic ? 'italic ' : ''}${line.bold ? 'bold ' : ''}${line.size * scale}px/${line.h * scale}px ${FAMILIES[line.family]}`;
  const box = { left: line.x * scale, top: line.y * scale, minWidth: line.w * scale, height: line.h * scale };

  const start = () => {
    setPaper(paperBehind(ref.current) ?? '#ffffff');
    onOpen();
  };

  if (!visible) {
    return (
      <button ref={ref} type="button" className="text-line" style={{ ...box, width: line.w * scale }} aria-label={`Change: ${line.text}`} onPointerDown={(event) => event.stopPropagation()} onClick={start} />
    );
  }
  const style = { ...box, font, color: line.color, background: paper };
  return open ? (
    <input
      className="text-line text-line--open"
      style={{ ...style, width: `calc(${widthOf(text, font)}px + 1em)` }}
      value={text}
      autoFocus
      autoComplete="off"
      spellCheck={false}
      aria-label={`Text, was: ${line.text}`}
      onPointerDown={(event) => event.stopPropagation()}
      onChange={(event) => onText(event.target.value)}
      onBlur={onClose}
      onKeyDown={(event) => {
        if (event.key === 'Escape') onText(line.text);
        if (event.key !== 'Enter' && event.key !== 'Escape') return;
        event.preventDefault();
        event.currentTarget.blur();
      }}
    />
  ) : (
    <button type="button" className="text-line text-line--changed" style={style} title={`Was: ${line.text}`} onPointerDown={(event) => event.stopPropagation()} onClick={onOpen}>
      {text || '\u00a0'}
    </button>
  );
}

let ruler: CanvasRenderingContext2D | null = null;
function widthOf(text: string, font: string): number {
  ruler ??= document.createElement('canvas').getContext('2d');
  if (!ruler) return text.length * 8;
  ruler.font = font;
  return ruler.measureText(text).width;
}

/** The page colour just beside a line, to cover the old words with. */
function paperBehind(line: HTMLElement | null): string | null {
  const canvas = line?.closest('.editor__page')?.querySelector('canvas');
  const context = canvas?.getContext('2d');
  if (!line || !canvas || !context) return null;
  const ratio = canvas.width / canvas.clientWidth;
  const x = Math.max(Math.round((line.offsetLeft - 3) * ratio), 0);
  const y = Math.min(Math.round((line.offsetTop + line.offsetHeight / 2) * ratio), canvas.height - 1);
  const [red, green, blue] = context.getImageData(x, y, 1, 1).data;
  return `rgb(${red}, ${green}, ${blue})`;
}
