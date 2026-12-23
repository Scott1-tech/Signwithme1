import { useEffect, useState, type FormEvent, type ReactNode } from 'react';
import { Link, Navigate, useNavigate, useParams } from 'react-router-dom';
import { toolsApi, type PdfInfo, type ToolOutput } from '../api/tools';
import { FileDrop } from '../components/FileDrop';
import { PageOrganizer, type PlacedPage } from '../components/PageOrganizer';
import { PagePicker } from '../components/PagePicker';
import { PageThumb } from '../components/PageThumb';
import { PdfViewer } from '../components/PdfViewer';
import { usePdfDocument } from '../hooks/usePdfDocument';
import { usePdfViewer } from '../hooks/usePdfViewer';
import { TOOLS, formatSize, handoff, type ToolInfo } from '../tools/catalog';
import { ToolIcon } from './PdfTools';

type Values = Record<string, string | number | boolean>;

const DEFAULTS: Record<string, Values> = {
  merge: { title: '', bookmarks: true },
  split: { mode: 'every', ranges: '', every: 1, max_mb: 5, direction: 'vertical' },
  rotate: { angle: 90, pages: '' },
  // Inches here, points on the wire.
  crop: { top: 0.5, right: 0.5, bottom: 0.5, left: 0.5, pages: '' },
  'page-numbers': { format: '{page}', position: 'bottom-center', start: 1, font_size: 10, pages: '' },
  'header-footer': { font_size: 10, pages: '' },
  watermark: { kind: 'text', text: '', opacity: 0.2, angle: 45, scale: 0.6, color: '#808080', pages: '' },
  protect: { open_password: '', owner_password: '', allow_print: true, allow_copy: true, allow_edit: true },
  unlock: { password: '' },
  compress: { level: 'balanced' },
  metadata: { title: '', author: '', subject: '', keywords: '' },
  extract: { pages: '' },
  delete: { pages: '' },
};

const POSITIONS = [
  ['top-left', 'Top left'],
  ['top-center', 'Top centre'],
  ['top-right', 'Top right'],
  ['bottom-left', 'Bottom left'],
  ['bottom-center', 'Bottom centre'],
  ['bottom-right', 'Bottom right'],
];

/** Tools that show every page to choose from. */
const PICKERS = new Set(['extract', 'delete', 'rotate']);
const EDGES = ['top', 'right', 'bottom', 'left'] as const;

export function PdfTool() {
  const { toolId } = useParams();
  const tool = TOOLS.find((entry) => entry.id === toolId);
  if (!tool) return <Navigate to="/tools" replace />;
  // Keyed, so moving to another tool starts clean.
  return <Workspace key={tool.id} tool={tool} />;
}

function Workspace({ tool }: { tool: ToolInfo }) {
  const [files, setFiles] = useState<File[]>([]);
  const [info, setInfo] = useState<PdfInfo | null>(null);
  const [values, setValues] = useState<Values>(DEFAULTS[tool.id] ?? {});
  const [placed, setPlaced] = useState<PlacedPage[]>([]);
  const [image, setImage] = useState<File | null>(null);
  const [result, setResult] = useState<ToolOutput | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const isMerge = tool.id === 'merge';
  const file = isMerge ? null : (files[0] ?? null);
  const total = info?.page_count ?? 0;
  const drawsPages = PICKERS.has(tool.id) || tool.id === 'organize' || tool.id === 'crop';
  const doc = usePdfDocument(drawsPages && info && !info.encrypted ? file : null);

  useEffect(() => {
    const passed = handoff.take();
    if (passed) setFiles([passed]);
  }, []);

  // Look at the file as soon as it is chosen, so the options can fit it.
  useEffect(() => {
    setInfo(null);
    if (!file) return;
    let cancelled = false;
    toolsApi
      .inspect(file)
      .then((found) => {
        if (cancelled) return;
        setInfo(found);
        setPlaced(
          Array.from({ length: found.page_count ?? 0 }, (_, i) => ({ key: `p${i + 1}`, page: i + 1, rotate: 0 })),
        );
        if (tool.id === 'metadata' && found.metadata) {
          const { title, author, subject, keywords } = found.metadata;
          setValues({ title, author, subject, keywords });
        }
      })
      .catch((cause) => {
        if (cancelled) return;
        setError(cause instanceof Error ? cause.message : 'That file could not be read');
        setFiles([]);
      });
    return () => {
      cancelled = true;
    };
  }, [file, tool.id]);

  // A finished file no longer matches once anything behind it changes.
  useEffect(() => setResult(null), [files, values, placed, image]);

  const set = (name: string, value: string | number | boolean) =>
    setValues((current) => ({ ...current, [name]: value }));

  const addFiles = (added: File[]) => {
    setError(null);
    setFiles((current) => (isMerge ? [...current, ...added] : added));
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const useImage = tool.id === 'watermark' && values.kind === 'image';
      setResult(await toolsApi.run(tool.id, files, toOptions(tool.id, values, placed), useImage ? image : null));
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Something went wrong');
    } finally {
      setBusy(false);
    }
  };

  const locked = info?.encrypted === true && tool.id !== 'unlock';
  const ready = isMerge ? files.length > 1 : Boolean(info) && !locked;

  return (
    <section className="page">
      <p className="crumb">
        <Link to="/tools">‹ PDF tools</Link>
      </p>
      <header className="tool-title">
        <ToolIcon path={tool.icon} />
        <div>
          <h1>{tool.name}</h1>
          <p className="hint">{tool.summary}</p>
        </div>
      </header>

      {error && <p className="alert alert--error" role="alert">{error}</p>}

      {files.length === 0 ? (
        <FileDrop multiple={isMerge} onFiles={addFiles} />
      ) : (
        <form onSubmit={submit}>
          {isMerge ? (
            <MergeList files={files} onChange={setFiles} onAdd={addFiles} />
          ) : (
            <div className="file-row">
              <strong>{files[0].name}</strong>
              <span className="hint">
                {formatSize(files[0].size)}
                {total > 0 && ` · ${total} page${total === 1 ? '' : 's'}`}
              </span>
              <button type="button" className="button button--link" onClick={() => setFiles([])}>
                Change file
              </button>
            </div>
          )}

          {!isMerge && !info && <p className="hint">Reading the file…</p>}
          {locked && (
            <p className="alert alert--warn">
              This file has a password. <UnlockLink file={files[0]} /> it first, then come back.
            </p>
          )}
          {info?.digitally_signed && (
            <p className="alert alert--warn">
              This file has a certificate signature. Any change, even this one, makes that signature show as
              invalid in the new file.
            </p>
          )}
          {tool.id === 'unlock' && info && !info.encrypted && (
            <p className="alert alert--warn">This file has no password, so there is nothing to unlock.</p>
          )}

          {(isMerge || (info && !locked)) && (
            <div className="card tool-options">
              <Options tool={tool} values={values} set={set} info={info} image={image} setImage={setImage} />
              {tool.id === 'crop' && doc && <CropPreview doc={doc} values={values} />}
              <button type="submit" className="button button--primary" disabled={busy || !ready}>
                {busy ? 'Working…' : tool.action}
              </button>
              {isMerge && files.length < 2 && <span className="hint"> Add at least one more PDF.</span>}
            </div>
          )}

          {result && <Result output={result} />}

          {!result && PICKERS.has(tool.id) && total > 0 && (
            <PagePicker
              doc={doc}
              total={total}
              value={String(values.pages ?? '')}
              onChange={(pages) => set('pages', pages)}
              tone={tool.id === 'delete' ? 'remove' : 'keep'}
              rotate={tool.id === 'rotate' ? Number(values.angle) : 0}
            />
          )}
          {!result && tool.id === 'organize' && total > 0 && (
            <PageOrganizer doc={doc} pages={placed} onChange={setPlaced} />
          )}
        </form>
      )}
    </section>
  );
}

function toOptions(tool: string, values: Values, placed: PlacedPage[]): Record<string, unknown> {
  switch (tool) {
    case 'organize':
      return { pages: placed.map(({ page, rotate }) => ({ page, rotate })) };
    case 'crop':
      return {
        pages: values.pages,
        ...Object.fromEntries(EDGES.map((edge) => [edge, Number(values[edge]) * 72])),
      };
    case 'header-footer': {
      const { font_size, pages, ...lines } = values;
      return { font_size, pages, lines };
    }
    case 'watermark': {
      const { kind, ...rest } = values;
      return kind === 'image' ? { ...rest, text: '' } : rest;
    }
    default:
      return values;
  }
}

interface OptionProps {
  tool: ToolInfo;
  values: Values;
  set: (name: string, value: string | number | boolean) => void;
  info: PdfInfo | null;
  image: File | null;
  setImage: (file: File | null) => void;
}

function Options({ tool, values, set, info, image, setImage }: OptionProps) {
  const text = (name: string, label: string, extra: { type?: string; hint?: string; placeholder?: string } = {}) => (
    <Field label={label} hint={extra.hint}>
      <input
        type={extra.type ?? 'text'}
        value={String(values[name] ?? '')}
        placeholder={extra.placeholder}
        autoComplete={extra.type === 'password' ? 'new-password' : 'off'}
        onChange={(event) => set(name, event.target.value)}
      />
    </Field>
  );
  const number = (name: string, label: string, min: number, max: number, step = 1) => (
    <Field label={label}>
      <input
        type="number"
        required
        min={min}
        max={max}
        step={step}
        value={String(values[name])}
        onChange={(event) => set(name, event.target.value === '' ? '' : Number(event.target.value))}
      />
    </Field>
  );
  const select = (name: string, label: string, choices: string[][]) => (
    <Field label={label}>
      <select
        value={String(values[name])}
        onChange={(event) =>
          set(name, typeof values[name] === 'number' ? Number(event.target.value) : event.target.value)
        }
      >
        {choices.map(([value, title]) => (
          <option key={value} value={value}>
            {title}
          </option>
        ))}
      </select>
    </Field>
  );
  const check = (name: string, label: string) => (
    <label className="check">
      <input type="checkbox" checked={Boolean(values[name])} onChange={(event) => set(name, event.target.checked)} />
      {label}
    </label>
  );
  const which = text('pages', 'Pages', { placeholder: 'All pages', hint: 'For example 1-3, 5, 8-. Leave blank for all.' });

  switch (tool.id) {
    case 'merge':
      return (
        <>
          {text('title', 'Title of the new document (optional)')}
          {check('bookmarks', 'Add a bookmark for each file')}
        </>
      );
    case 'organize':
      return <p className="hint">Drag pages into the order you want, or use the buttons under each page.</p>;
    case 'extract':
      return text('pages', 'Pages to keep', { placeholder: '1-3, 5', hint: 'Type pages, or click them below.' });
    case 'delete':
      return text('pages', 'Pages to delete', { placeholder: '2, 4-6', hint: 'Type pages, or click them below.' });
    case 'rotate':
      return (
        <div className="field-row">
          {select('angle', 'Turn', [['90', 'Right'], ['270', 'Left'], ['180', 'Upside down']])}
          {text('pages', 'Pages', { placeholder: 'All pages', hint: 'Type pages, or click them below.' })}
        </div>
      );
    case 'split':
      return (
        <div className="field-row">
          {select('mode', 'How to split', [
            ['every', 'Every few pages'],
            ['ranges', 'By page ranges'],
            ['size', 'By file size'],
            ...(info?.bookmarks ? [['bookmarks', `By bookmarks (${info.bookmarks})`]] : []),
            ['half', 'Cut each page in half'],
          ])}
          {values.mode === 'every' && number('every', 'Pages in each file', 1, 3000)}
          {values.mode === 'ranges' &&
            text('ranges', 'Ranges', { placeholder: '1-3, 4-6, 7-', hint: 'Each range becomes its own file.' })}
          {values.mode === 'size' && number('max_mb', 'Largest file size (MB)', 0.1, 500, 0.1)}
          {values.mode === 'half' &&
            select('direction', 'Cut', [['vertical', 'Left and right'], ['horizontal', 'Top and bottom']])}
        </div>
      );
    case 'crop':
      return (
        <>
          <div className="field-row">
            {EDGES.map((edge) => (
              <div key={edge}>{number(edge, `${edge[0].toUpperCase()}${edge.slice(1)} (inches)`, 0, 50, 0.05)}</div>
            ))}
          </div>
          {which}
          <p className="hint">
            Cropping hides the margins; it does not erase them. Do not use it to remove private information.
          </p>
        </>
      );
    case 'page-numbers':
      return (
        <>
          <div className="field-row">
            {select('format', 'Looks like', [
              ['{page}', '1'],
              ['Page {page}', 'Page 1'],
              ['{page} of {pages}', '1 of 10'],
              ['Page {page} of {pages}', 'Page 1 of 10'],
            ])}
            {select('position', 'Position', POSITIONS)}
            {number('start', 'Start at', 0, 100000)}
            {number('font_size', 'Text size', 6, 48)}
          </div>
          {which}
        </>
      );
    case 'header-footer':
      return (
        <>
          <div className="field-grid">
            {POSITIONS.map(([name, label]) => (
              <div key={name}>{text(name, label)}</div>
            ))}
          </div>
          <p className="hint">
            You can write {'{page}'}, {'{pages}'} and {'{date}'}; they are filled in on each page.
          </p>
          <div className="field-row">
            {number('font_size', 'Text size', 6, 48)}
            {which}
          </div>
        </>
      );
    case 'watermark':
      return (
        <>
          <div className="field-row">
            {select('kind', 'Watermark', [['text', 'Text'], ['image', 'Image or logo']])}
            {values.kind === 'text' ? (
              text('text', 'Text', { placeholder: 'COPY' })
            ) : (
              <Field label="PNG or JPEG image" hint={image?.name}>
                <input type="file" accept="image/png,image/jpeg" onChange={(e) => setImage(e.target.files?.[0] ?? null)} />
              </Field>
            )}
            {values.kind === 'text' && (
              <Field label="Colour">
                <input type="color" value={String(values.color)} onChange={(event) => set('color', event.target.value)} />
              </Field>
            )}
          </div>
          <div className="field-row">
            {select('opacity', 'Strength', [['0.1', 'Very light'], ['0.2', 'Light'], ['0.4', 'Medium'], ['0.8', 'Strong']])}
            {select('angle', 'Direction', [['45', 'Diagonal'], ['0', 'Straight']])}
            {select('scale', 'Size', [['0.3', 'Small'], ['0.6', 'Medium'], ['0.9', 'Large']])}
            {which}
          </div>
        </>
      );
    case 'protect':
      return (
        <>
          {text('open_password', 'Password to open the file', { type: 'password', hint: 'Leave blank if anyone may open it.' })}
          <p className="field__label">People who open it may</p>
          {check('allow_print', 'Print')}
          {check('allow_copy', 'Copy text and images')}
          {check('allow_edit', 'Change it and fill in forms')}
          {text('owner_password', 'Permissions password', {
            type: 'password',
            hint: 'Needed to lift these limits later. Must differ from the opening password.',
          })}
          <p className="hint">Keep the password somewhere safe. It is not stored here and cannot be recovered.</p>
        </>
      );
    case 'unlock':
      return text('password', 'Current password', {
        type: 'password',
        hint: 'If the file opens without a password but is locked against changes, enter its permissions password.',
      });
    case 'flatten':
      return (
        <p className="hint">
          Filled fields and comments become part of the page and can no longer be edited. Links keep working.
        </p>
      );
    case 'compress':
      return select('level', 'How much', [
        ['light', 'A little: best picture quality'],
        ['balanced', 'Balanced: good for email'],
        ['strong', 'As small as possible: pictures lose detail'],
      ]);
    case 'metadata':
      return (
        <>
          {text('title', 'Title')}
          {text('author', 'Author')}
          {text('subject', 'Subject')}
          {text('keywords', 'Keywords', { hint: 'Separate with commas.' })}
          <dl className="facts">
            <div><dt>Made with</dt><dd>{info?.metadata?.creator || '–'}</dd></div>
            <div><dt>Created</dt><dd>{showDate(info?.metadata?.created)}</dd></div>
            <div><dt>Last changed</dt><dd>{showDate(info?.metadata?.modified)}</dd></div>
          </dl>
          <p className="hint">The created date stays as it is. The last changed date is set to now when you save.</p>
        </>
      );
    default:
      return null;
  }
}

function showDate(value: string | null | undefined): string {
  if (!value) return '–';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '–' : date.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
}

function Field({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <label className="field">
      <span>{label}</span>
      {children}
      {hint && <small className="hint">{hint}</small>}
    </label>
  );
}

function UnlockLink({ file }: { file: File }) {
  return (
    <Link to="/tools/unlock" onClick={() => handoff.give(file)}>
      Unlock
    </Link>
  );
}

function MergeList({ files, onChange, onAdd }: { files: File[]; onChange: (files: File[]) => void; onAdd: (files: File[]) => void }) {
  const move = (from: number, to: number) => {
    const next = [...files];
    next.splice(to, 0, ...next.splice(from, 1));
    onChange(next);
  };
  return (
    <div className="card">
      <ol className="merge-list">
        {files.map((file, index) => (
          <li key={`${file.name}-${file.size}-${index}`}>
            <span className="merge-list__name">{file.name}</span>
            <span className="hint">{formatSize(file.size)}</span>
            <button type="button" className="button" disabled={index === 0} aria-label={`Move ${file.name} up`} onClick={() => move(index, index - 1)}>↑</button>
            <button type="button" className="button" disabled={index === files.length - 1} aria-label={`Move ${file.name} down`} onClick={() => move(index, index + 1)}>↓</button>
            <button type="button" className="button" aria-label={`Remove ${file.name}`} onClick={() => onChange(files.filter((_, i) => i !== index))}>✕</button>
          </li>
        ))}
      </ol>
      <FileDrop multiple compact onFiles={onAdd} />
    </div>
  );
}

function CropPreview({ doc, values }: { doc: NonNullable<ReturnType<typeof usePdfDocument>>; values: Values }) {
  const [size, setSize] = useState<{ width: number; height: number } | null>(null);
  useEffect(() => {
    let cancelled = false;
    void doc.getPage(1).then((page) => {
      const { width, height } = page.getViewport({ scale: 1 });
      if (!cancelled) setSize({ width, height });
    });
    return () => {
      cancelled = true;
    };
  }, [doc]);
  if (!size) return null;
  const percent = (edge: (typeof EDGES)[number]) =>
    `${Math.min((Number(values[edge]) * 72 * 100) / (edge === 'top' || edge === 'bottom' ? size.height : size.width), 100)}%`;
  return (
    <div className="crop-preview">
      <span className="crop-preview__page">
        <PageThumb doc={doc} page={1} width={240} />
        <span className="crop-preview__box" style={{ top: percent('top'), right: percent('right'), bottom: percent('bottom'), left: percent('left') }} />
      </span>
      <small className="hint">Page 1. The part inside the box stays.</small>
    </div>
  );
}

function Result({ output }: { output: ToolOutput }) {
  const navigate = useNavigate();
  const isPdf = output.blob.type === 'application/pdf';
  const isLocked = output.filename.endsWith('-protected.pdf');
  const [url, setUrl] = useState<string>();
  useEffect(() => {
    // Made and released by the same effect, so the link can never outlive it.
    const link = URL.createObjectURL(output.blob);
    setUrl(link);
    return () => URL.revokeObjectURL(link);
  }, [output]);
  const compressed = output.filename.endsWith('-compressed.pdf');
  const saved = Math.round((1 - output.blob.size / output.originalSize) * 100);

  return (
    <div className="card result" role="status">
      <div className="result__bar">
        <div>
          <strong>{output.filename}</strong>
          <p className="hint">
            {isPdf ? `${output.pageCount} page${output.pageCount === 1 ? '' : 's'}` : `${output.pageCount} files in a ZIP`}
            {' · '}
            {formatSize(output.blob.size)}
            {compressed && saved > 0 && ` · ${saved}% smaller (was ${formatSize(output.originalSize)})`}
          </p>
        </div>
        <a className="button button--primary" href={url} download={output.filename}>
          Download
        </a>
        {isPdf && !isLocked && (
          <select
            className="result__next"
            aria-label="Use this file in another tool"
            value=""
            onChange={(event) => {
              handoff.give(new File([output.blob], output.filename, { type: 'application/pdf' }));
              navigate(`/tools/${event.target.value}`);
            }}
          >
            <option value="">Use in another tool…</option>
            {TOOLS.filter((entry) => entry.id !== 'unlock').map((entry) => (
              <option key={entry.id} value={entry.id}>
                {entry.name}
              </option>
            ))}
          </select>
        )}
      </div>
      {output.notice && <p className="alert alert--warn">{output.notice}</p>}
      {isPdf && !isLocked && <Preview blob={output.blob} />}
    </div>
  );
}

function Preview({ blob }: { blob: Blob }) {
  const [data, setData] = useState<ArrayBuffer | null>(null);
  useEffect(() => {
    let cancelled = false;
    void blob.arrayBuffer().then((buffer) => !cancelled && setData(buffer));
    return () => {
      cancelled = true;
    };
  }, [blob]);
  return <PdfViewer viewer={usePdfViewer(data)} />;
}
