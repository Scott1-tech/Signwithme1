export interface ToolInfo {
  id: string;
  name: string;
  summary: string;
  action: string;
  group: 'Pages' | 'Add to pages' | 'Security' | 'File';
  /** Outline icon, drawn on a 24 x 24 grid. */
  icon: string;
}

export const TOOLS: ToolInfo[] = [
  { id: 'merge', name: 'Merge', summary: 'Join several PDFs into one', action: 'Merge files', group: 'Pages', icon: 'M4 4h7v9H4zM13 11h7v9h-7zM15 4h5v4M9 20H4v-4' },
  { id: 'organize', name: 'Organize', summary: 'Reorder, turn, copy and remove pages', action: 'Save new order', group: 'Pages', icon: 'M4 4h6v7H4zM14 4h6v7h-6zM4 15h6v5H4zM17 14v6M14 17l3 3 3-3' },
  { id: 'extract', name: 'Extract', summary: 'Save chosen pages as a new PDF', action: 'Extract pages', group: 'Pages', icon: 'M6 3h9l4 4v5M6 3v18h6M14 18h7M18 15l3 3-3 3' },
  { id: 'split', name: 'Split', summary: 'Cut one PDF into several files', action: 'Split file', group: 'Pages', icon: 'M4 4h16v5H4zM4 15h16v5H4zM3 12h3M10 12h4M18 12h3' },
  { id: 'delete', name: 'Delete pages', summary: 'Remove pages you do not need', action: 'Delete pages', group: 'Pages', icon: 'M5 7h14M9 7V4h6v3M7 7l1 13h8l1-13M10 11v5M14 11v5' },
  { id: 'rotate', name: 'Rotate', summary: 'Turn pages the right way up', action: 'Rotate pages', group: 'Pages', icon: 'M20 12a8 8 0 1 1-2.5-5.8M20 3v5h-5' },
  { id: 'crop', name: 'Crop', summary: 'Trim the margins of pages', action: 'Crop pages', group: 'Pages', icon: 'M7 2v15h15M2 7h15v15' },
  { id: 'page-numbers', name: 'Page numbers', summary: 'Number the pages', action: 'Add page numbers', group: 'Add to pages', icon: 'M6 3h12v18H6zM11 15l2-1v4M10 18h5' },
  { id: 'header-footer', name: 'Header & footer', summary: 'Add text to the top or bottom', action: 'Add text', group: 'Add to pages', icon: 'M5 3h14v18H5zM8 7h8M8 17h8' },
  { id: 'watermark', name: 'Watermark', summary: 'Put text or a logo across pages', action: 'Add watermark', group: 'Add to pages', icon: 'M12 3c4 5 6 8 6 11a6 6 0 0 1-12 0c0-3 2-6 6-11z' },
  { id: 'protect', name: 'Protect', summary: 'Add a password or limits', action: 'Protect file', group: 'Security', icon: 'M6 11h12v9H6zM9 11V8a3 3 0 0 1 6 0v3' },
  { id: 'unlock', name: 'Unlock', summary: 'Remove a password you know', action: 'Unlock file', group: 'Security', icon: 'M6 11h12v9H6zM9 11V8a3 3 0 0 1 5.8-1' },
  { id: 'flatten', name: 'Flatten', summary: 'Make filled forms read-only', action: 'Flatten file', group: 'Security', icon: 'M12 4l8 4-8 4-8-4zM4 14l8 4 8-4' },
  { id: 'compress', name: 'Compress', summary: 'Make the file smaller', action: 'Compress file', group: 'File', icon: 'M12 3v6M9 6l3 3 3-3M12 21v-6M9 18l3-3 3 3M4 12h16' },
  { id: 'metadata', name: 'Document details', summary: 'Edit title, author and keywords', action: 'Save details', group: 'File', icon: 'M4 4h9l7 7-9 9-7-7zM8.5 8.5h.01' },
];

export const GROUPS: ToolInfo['group'][] = ['Pages', 'Add to pages', 'Security', 'File'];

/** Mirrors the server's parser closely enough to light up thumbnails while
 *  typing. The server has the final word on what is valid. */
export function pagesFromText(text: string, total: number): Set<number> {
  const pages = new Set<number>();
  for (const part of text.split(/[,;]/)) {
    const match = /^\s*(\d+)?\s*(-)?\s*(\d+)?\s*$/.exec(part);
    if (!match || (!match[1] && !match[3])) continue;
    const start = Number(match[1] ?? 1);
    const end = match[2] ? Number(match[3] ?? total) : start;
    for (let page = Math.max(1, Math.min(start, end)); page <= Math.min(total, Math.max(start, end)); page += 1) {
      pages.add(page);
    }
  }
  return pages;
}

export function textFromPages(pages: Set<number>): string {
  const sorted = [...pages].sort((a, b) => a - b);
  const parts: string[] = [];
  for (let i = 0; i < sorted.length; i += 1) {
    const start = sorted[i];
    while (sorted[i + 1] === sorted[i] + 1) i += 1;
    parts.push(start === sorted[i] ? `${start}` : `${start}-${sorted[i]}`);
  }
  return parts.join(', ');
}

export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** Carries a file from one tool to the next without another upload dialog. */
let waiting: File | null = null;
export const handoff = {
  give: (file: File) => {
    waiting = file;
  },
  take: (): File | null => {
    const file = waiting;
    waiting = null;
    return file;
  },
};
