import { Link } from 'react-router-dom';
import { GROUPS, TOOLS } from '../tools/catalog';

export function ToolIcon({ path }: { path: string }) {
  return (
    <svg className="tool-icon" viewBox="0 0 24 24" aria-hidden="true">
      <path d={path} />
    </svg>
  );
}

export function PdfTools() {
  return (
    <section className="page">
      <header className="page__header">
        <div>
          <h1>PDF tools</h1>
          <p className="hint">
            Each tool gives you a new file. Your original, and the contracts saved here, are not changed.
          </p>
        </div>
      </header>
      {GROUPS.map((group) => (
        <div key={group} className="tool-group">
          <h2>{group}</h2>
          <div className="tool-grid">
            {TOOLS.filter((tool) => tool.group === group).map((tool) => (
              <Link key={tool.id} to={`/tools/${tool.id}`} className="tool-card">
                <ToolIcon path={tool.icon} />
                <span>
                  <strong>{tool.name}</strong>
                  <span>{tool.summary}</span>
                </span>
              </Link>
            ))}
          </div>
        </div>
      ))}
    </section>
  );
}
