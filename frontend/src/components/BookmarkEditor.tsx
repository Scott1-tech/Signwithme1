export interface BookmarkRow {
  key: string;
  title: string;
  page: number;
  level: number;
}

interface Props {
  rows: BookmarkRow[];
  total: number;
  onChange: (rows: BookmarkRow[]) => void;
}

let made = 0;

export function BookmarkEditor({ rows, total, onChange }: Props) {
  const patch = (index: number, change: Partial<BookmarkRow>) =>
    onChange(rows.map((row, i) => (i === index ? { ...row, ...change } : row)));
  const move = (from: number, to: number) => {
    const next = [...rows];
    next.splice(to, 0, ...next.splice(from, 1));
    onChange(next);
  };

  return (
    <div>
      {rows.length === 0 && <p className="hint">No bookmarks yet.</p>}
      <ol className="merge-list bookmarks">
        {rows.map((row, index) => (
          <li key={row.key} style={{ paddingLeft: row.level * 24 }}>
            <input className="bookmarks__title" required maxLength={300} aria-label="Bookmark title" placeholder="Title" value={row.title} onChange={(event) => patch(index, { title: event.target.value })} />
            <label>
              Page{' '}
              <input type="number" required min={1} max={total} value={row.page || ''} onChange={(event) => patch(index, { page: Number(event.target.value) })} />
            </label>
            <button type="button" className="button" title="Move left" aria-label={`Move ${row.title} out a level`} disabled={row.level === 0} onClick={() => patch(index, { level: row.level - 1 })}>⇤</button>
            <button type="button" className="button" title="Put under the one above" aria-label={`Put ${row.title} under the one above`} disabled={index === 0 || row.level > rows[index - 1].level || row.level >= 5} onClick={() => patch(index, { level: row.level + 1 })}>⇥</button>
            <button type="button" className="button" aria-label={`Move ${row.title} up`} disabled={index === 0} onClick={() => move(index, index - 1)}>↑</button>
            <button type="button" className="button" aria-label={`Move ${row.title} down`} disabled={index === rows.length - 1} onClick={() => move(index, index + 1)}>↓</button>
            <button type="button" className="button" aria-label={`Remove ${row.title}`} onClick={() => onChange(rows.filter((_, i) => i !== index))}>✕</button>
          </li>
        ))}
      </ol>
      <button
        type="button"
        className="button bookmarks__add"
        onClick={() => onChange([...rows, { key: `new-${(made += 1)}`, title: '', page: Math.min((rows[rows.length - 1]?.page ?? 0) + 1, total), level: rows[rows.length - 1]?.level ?? 0 }])}
      >
        Add a bookmark
      </button>
    </div>
  );
}
