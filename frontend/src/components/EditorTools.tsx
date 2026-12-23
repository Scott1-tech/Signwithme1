import { useRef, useState } from 'react';
import type { PDFDocumentProxy } from 'pdfjs-dist';
import { toolsApi, type FormField } from '../api/tools';
import { trimPicture } from '../tools/catalog';
import { PageEditor, measureText, type EditorItem, type Stamp } from './PageEditor';
import { SignaturePad } from './SignaturePad';
import { TextLayer, type TextChanges } from './TextLayer';

export type EditorKind = 'fill-sign' | 'edit' | 'create-form' | 'redact';

interface Props {
  tool: EditorKind;
  file: File;
  doc: PDFDocumentProxy;
  fields: FormField[];
  items: EditorItem[];
  onItems: (items: EditorItem[]) => void;
  answers: Record<string, string>;
  onAnswers: (answers: Record<string, string>) => void;
  changes: TextChanges;
  onChanges: (changes: TextChanges) => void;
}

const INK = '#111827';
const STAMPS: Record<string, Stamp> = {
  check: { kind: 'check', w: 16, h: 16, color: INK },
  cross: { kind: 'cross', w: 16, h: 16, color: INK },
  box: { kind: 'box', w: 120, h: 40, color: '#b42318' },
  highlight: { kind: 'highlight', w: 140, h: 18, color: '#ffd500' },
  redact: { kind: 'redact', w: 140, h: 18 },
  'field-text': { kind: 'field-text', w: 200, h: 22, name: 'Text' },
  'field-multiline': { kind: 'field-multiline', w: 260, h: 70, name: 'Long text' },
  'field-checkbox': { kind: 'field-checkbox', w: 16, h: 16, name: 'Tick box' },
  'field-dropdown': { kind: 'field-dropdown', w: 160, h: 22, name: 'List', options: 'Yes\nNo' },
};

const BUTTONS: Record<EditorKind, [string, string][]> = {
  'fill-sign': [['signature', 'Signature'], ['text', 'Text'], ['date', "Today's date"], ['check', 'Tick'], ['cross', 'Cross']],
  edit: [['text', 'Add text'], ['picture', 'Picture'], ['highlight', 'Highlight'], ['box', 'Box'], ['check', 'Tick'], ['cross', 'Cross']],
  'create-form': [['field-text', 'Text box'], ['field-multiline', 'Long text'], ['field-checkbox', 'Tick box'], ['field-dropdown', 'List']],
  redact: [['redact', 'Mark an area']],
};

function textStamp(text: string, size: number, color: string, bold: boolean): Stamp {
  return { kind: 'text', text, size, color, bold, ...measureText(text, size, bold) };
}

export function EditorTools({ tool, file, doc, fields, items, onItems, answers, onAnswers, changes, onChanges }: Props) {
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<string | null>(null);
  const [armed, setArmed] = useState<string | null>(tool === 'redact' ? 'redact' : null);
  const [stamp, setStamp] = useState<Stamp | null>(tool === 'redact' ? STAMPS.redact : null);
  const [signing, setSigning] = useState(false);
  const [look, setLook] = useState({ size: 12, color: INK, bold: false });
  const [message, setMessage] = useState<string | null>(null);
  const pictureRef = useRef<HTMLInputElement>(null);
  const current = items.find((item) => item.key === selected);

  const arm = (name: string | null, next: Stamp | null) => {
    setArmed(name);
    setStamp(next);
    if (next) setSelected(null);
  };
  const armPicture = async (name: string, url: string, widest: number) => {
    try {
      const picture = await trimPicture(url, name === 'signature');
      const w = Math.min(widest, picture.width);
      arm(name, { kind: 'image', src: picture.src, w, h: (w * picture.height) / picture.width });
    } catch {
      setMessage('That picture could not be opened. Use a PNG or JPEG.');
    }
  };
  const press = (name: string) => {
    setMessage(null);
    if (armed === name) return arm(null, null);
    if (name === 'signature') return setSigning(true);
    if (name === 'picture') return pictureRef.current?.click();
    if (name === 'text') return arm(name, textStamp('', look.size, look.color, look.bold));
    if (name === 'date') {
      const today = new Date().toLocaleDateString('en-US', { month: '2-digit', day: '2-digit', year: 'numeric' });
      return arm(name, textStamp(today, look.size, look.color, look.bold));
    }
    const base = STAMPS[name];
    const count = items.filter((item) => item.kind === base.kind).length + 1;
    return arm(name, base.name ? { ...base, name: `${base.name} ${count}` } : base);
  };
  const placed = () => {
    // Fields and redactions usually come in numbers; the rest one at a time.
    if (tool === 'redact') return;
    arm(null, null);
  };
  const change = (values: Partial<EditorItem>) => {
    if (!current) return;
    const next = { ...current, ...values };
    if (next.kind === 'text') Object.assign(next, measureText(next.text ?? '', next.size ?? 12, next.bold));
    onItems(items.map((item) => (item.key === current.key ? next : item)));
  };
  const restyle = (values: Partial<typeof look>) => {
    setLook({ ...look, ...values });
    change(values);
  };
  const styled = current?.kind === 'text' || armed === 'text' || armed === 'date';
  const shownLook = current?.kind === 'text' ? { size: current.size ?? 12, color: current.color ?? INK, bold: Boolean(current.bold) } : look;

  return (
    <div className="card editor-card">
      {tool === 'redact' && (
        <FindBar file={file} onFound={(found) => { onItems([...items, ...found]); if (found[0]) setPage(found[0].page); }} />
      )}
      <div className="editor-bar" role="toolbar" aria-label="Add to the page">
        {BUTTONS[tool].map(([name, label]) => (
          <button key={name} type="button" className={`chip${armed === name ? ' chip--active' : ''}`} aria-pressed={armed === name} onClick={() => press(name)}>
            {label}
          </button>
        ))}
        {styled && (
          <span className="editor-bar__style">
            <input type="number" min={6} max={96} aria-label="Text size" value={shownLook.size} onChange={(event) => restyle({ size: Math.min(Math.max(Number(event.target.value) || 12, 4), 200) })} />
            <input type="color" aria-label="Text colour" value={shownLook.color} onChange={(event) => restyle({ color: event.target.value })} />
            <label className="check"><input type="checkbox" checked={shownLook.bold} onChange={(event) => restyle({ bold: event.target.checked })} />Bold</label>
          </span>
        )}
      </div>
      <p className="hint editor-hint" aria-live="polite">
        {message ??
          (stamp
            ? stamp.kind === 'text' ? 'Click where the text should go.' : 'Click the page to place it, or drag to choose the size.'
            : tool === 'fill-sign' && fields.length > 0
              ? 'Fill in the fields on the page. Add anything else with the buttons above.'
              : tool === 'edit'
                ? 'Click any line to change its words. Use the buttons to add something new.'
                : 'Choose what to add. Drag things to move them.')}
      </p>
      {current?.kind.startsWith('field-') && (
        <div className="field-row">
          <label className="field">
            <span>Field name</span>
            <input value={current.name} maxLength={100} onChange={(event) => change({ name: event.target.value })} />
          </label>
          {current.kind === 'field-dropdown' && (
            <label className="field">
              <span>Choices, one per line</span>
              <textarea className="field__textarea" value={current.options} onChange={(event) => change({ options: event.target.value })} />
            </label>
          )}
          <label className="check"><input type="checkbox" checked={Boolean(current.required)} onChange={(event) => change({ required: event.target.checked })} />Must be filled in</label>
        </div>
      )}
      <PageEditor
        doc={doc}
        page={page}
        onPage={(next) => { setPage(next); setSelected(null); }}
        items={items}
        onItems={onItems}
        selected={selected}
        onSelect={setSelected}
        stamp={stamp}
        onPlaced={placed}
        layer={tool === 'fill-sign' ? (number, scale) => (
          <FieldLayer fields={fields.filter((field) => field.page === number)} scale={scale} answers={answers} onAnswers={onAnswers} />
        ) : tool === 'edit' ? (number, scale) => (
          <TextLayer file={file} page={number} scale={scale} changes={changes} onChanges={onChanges} onError={setMessage} />
        ) : undefined}
      />
      <input
        ref={pictureRef}
        type="file"
        accept="image/png,image/jpeg"
        hidden
        onChange={(event) => {
          const picked = event.target.files?.[0];
          event.target.value = '';
          if (picked) void armPicture('picture', URL.createObjectURL(picked), 220);
        }}
      />
      {signing && (
        <SignaturePad
          onCancel={() => setSigning(false)}
          onConfirm={(url) => { setSigning(false); void armPicture('signature', url, 150); }}
        />
      )}
    </div>
  );
}

/** The document's own fields, as real inputs lying exactly over them. */
function FieldLayer({ fields, scale, answers, onAnswers }: { fields: FormField[]; scale: number; answers: Record<string, string>; onAnswers: (answers: Record<string, string>) => void }) {
  return (
    <>
      {fields.map((field, index) => {
        const value = answers[field.name] ?? field.value;
        const set = (next: string) => onAnswers({ ...answers, [field.name]: next });
        const box = { left: field.x * scale, top: field.y * scale, width: field.w * scale, height: field.h * scale };
        const shared = {
          className: 'form-input',
          'aria-label': field.name,
          title: field.name,
          onPointerDown: (event: React.PointerEvent) => event.stopPropagation(),
          // Enter should not send the whole form off half filled.
          onKeyDown: (event: React.KeyboardEvent) => event.key === 'Enter' && !field.multiline && event.preventDefault(),
        };
        const font = { fontSize: Math.min(field.multiline ? 11 : field.h * 0.62, 12) * scale };
        const key = `${field.name}-${index}`;
        if (field.type === 'checkbox' || field.type === 'radio') {
          return (
            <input key={key} {...shared} type={field.type} style={box} checked={value === field.on}
              onChange={(event) => set(event.target.checked ? (field.on ?? '') : '')} />
          );
        }
        if (field.type === 'choice') {
          return (
            <select key={key} {...shared} style={{ ...box, ...font }} value={value} onChange={(event) => set(event.target.value)}>
              {!field.options.some((option) => option.value === value) && <option value={value}>{value}</option>}
              {field.options.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
            </select>
          );
        }
        return field.multiline ? (
          <textarea key={key} {...shared} style={{ ...box, ...font }} value={value} maxLength={field.max_length ?? undefined} onChange={(event) => set(event.target.value)} />
        ) : (
          <input key={key} {...shared} style={{ ...box, ...font }} value={value} maxLength={field.max_length ?? undefined} autoComplete="off" onChange={(event) => set(event.target.value)} />
        );
      })}
    </>
  );
}

function FindBar({ file, onFound }: { file: File; onFound: (items: EditorItem[]) => void }) {
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const find = async () => {
    if (!text.trim()) return;
    setBusy(true);
    try {
      const { matches } = await toolsApi.find(file, text);
      onFound(matches.map((match, index) => ({ ...match, key: `find-${Date.now()}-${index}`, kind: 'redact' })));
      const pages = new Set(matches.map((match) => match.page)).size;
      setMessage(
        matches.length === 0
          ? 'Not found. If this is a scan, its words are part of a picture: mark them by hand.'
          : `Marked ${matches.length} place${matches.length === 1 ? '' : 's'} on ${pages} page${pages === 1 ? '' : 's'}.`,
      );
    } catch (cause) {
      setMessage(cause instanceof Error ? cause.message : 'The search failed');
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="find-bar">
      <label className="field">
        <span>Find text to redact</span>
        <input
          value={text}
          maxLength={200}
          autoComplete="off"
          placeholder="A name, SSN or phone number"
          onChange={(event) => setText(event.target.value)}
          onKeyDown={(event) => {
            if (event.key !== 'Enter') return;
            event.preventDefault();
            void find();
          }}
        />
      </label>
      <button type="button" className="button" disabled={busy || !text.trim()} onClick={() => void find()}>
        {busy ? 'Searching…' : 'Mark all'}
      </button>
      {message && <span className="hint" role="status">{message}</span>}
    </div>
  );
}
