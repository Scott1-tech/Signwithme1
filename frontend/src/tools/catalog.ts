export interface ToolInfo {
  id: string;
  name: string;
  summary: string;
  action: string;
  group: 'Fill, sign & edit' | 'Pages' | 'Add to pages' | 'Security' | 'File';
  /** Outline icon, drawn on a 24 x 24 grid. */
  icon: string;
}

export const TOOLS: ToolInfo[] = [
  { id: 'fill-sign', name: 'Fill & sign', summary: 'Fill in a form and add your signature', action: 'Save document', group: 'Fill, sign & edit', icon: 'M4 19c3-1 4-9 7-9 2 0 0 6 2 6s2-3 4-3 1 2 3 2M4 22h16M14 7l5-5 2 2-5 5-3 1z' },
  { id: 'edit', name: 'Add text & pictures', summary: 'Type, highlight or place a picture', action: 'Save document', group: 'Fill, sign & edit', icon: 'M4 6V4h10v2M9 4v11M7 15h4M14 13h7v7h-7zM14 18l2-2 3 4' },
  { id: 'create-form', name: 'Create a form', summary: 'Add fields people can fill in', action: 'Save form', group: 'Fill, sign & edit', icon: 'M4 5h16v5H4zM7 7.5h.01M4 14h5v5H4zM5.5 16.5l1 1 1.5-2M12 16.5h8' },
  { id: 'redact', name: 'Redact', summary: 'Black out private information for good', action: 'Redact for good', group: 'Fill, sign & edit', icon: 'M5 3h14v18H5zM8 7h8M8 11h8v3H8zM8 13h8M8 12h8M8 18h5' },
  { id: 'merge', name: 'Merge', summary: 'Join several PDFs into one', action: 'Merge files', group: 'Pages', icon: 'M4 4h7v9H4zM13 11h7v9h-7zM15 4h5v4M9 20H4v-4' },
  { id: 'organize', name: 'Organize', summary: 'Reorder, turn, copy and remove pages', action: 'Save new order', group: 'Pages', icon: 'M4 4h6v7H4zM14 4h6v7h-6zM4 15h6v5H4zM17 14v6M14 17l3 3 3-3' },
  { id: 'extract', name: 'Extract', summary: 'Save chosen pages as a new PDF', action: 'Extract pages', group: 'Pages', icon: 'M6 3h9l4 4v5M6 3v18h6M14 18h7M18 15l3 3-3 3' },
  { id: 'split', name: 'Split', summary: 'Cut one PDF into several files', action: 'Split file', group: 'Pages', icon: 'M4 4h16v5H4zM4 15h16v5H4zM3 12h3M10 12h4M18 12h3' },
  { id: 'delete', name: 'Delete pages', summary: 'Remove pages you do not need', action: 'Delete pages', group: 'Pages', icon: 'M5 7h14M9 7V4h6v3M7 7l1 13h8l1-13M10 11v5M14 11v5' },
  { id: 'rotate', name: 'Rotate', summary: 'Turn pages the right way up', action: 'Rotate pages', group: 'Pages', icon: 'M20 12a8 8 0 1 1-2.5-5.8M20 3v5h-5' },
  { id: 'crop', name: 'Crop', summary: 'Trim the margins of pages', action: 'Crop pages', group: 'Pages', icon: 'M7 2v15h15M2 7h15v15' },
  { id: 'page-numbers', name: 'Page numbers', summary: 'Number the pages', action: 'Add page numbers', group: 'Add to pages', icon: 'M6 3h12v18H6zM11 15l2-1v4M10 18h5' },
  { id: 'header-footer', name: 'Header & footer', summary: 'Add text to the top or bottom', action: 'Add text', group: 'Add to pages', icon: 'M5 3h14v18H5zM8 7h8M8 17h8' },
  { id: 'bates', name: 'Bates numbers', summary: 'Number pages across several files', action: 'Add numbers', group: 'Add to pages', icon: 'M7 3h12v14H7zM4 7v14h11M10 13h6M12 7v3M14 7v3' },
  { id: 'watermark', name: 'Watermark', summary: 'Put text or a logo across pages', action: 'Add watermark', group: 'Add to pages', icon: 'M12 3c4 5 6 8 6 11a6 6 0 0 1-12 0c0-3 2-6 6-11z' },
  { id: 'protect', name: 'Protect', summary: 'Add a password or limits', action: 'Protect file', group: 'Security', icon: 'M6 11h12v9H6zM9 11V8a3 3 0 0 1 6 0v3' },
  { id: 'unlock', name: 'Unlock', summary: 'Remove a password you know', action: 'Unlock file', group: 'Security', icon: 'M6 11h12v9H6zM9 11V8a3 3 0 0 1 5.8-1' },
  { id: 'flatten', name: 'Flatten', summary: 'Make filled forms read-only', action: 'Flatten file', group: 'Security', icon: 'M12 4l8 4-8 4-8-4zM4 14l8 4 8-4' },
  { id: 'pdf-to-images', name: 'PDF to pictures', summary: 'Save pages as JPG or PNG', action: 'Make pictures', group: 'File', icon: 'M4 5h16v14H4zM4 16l5-5 4 4 3-3 4 4M15 9h.01' },
  { id: 'images-to-pdf', name: 'Pictures to PDF', summary: 'Turn photos and scans into one PDF', action: 'Make PDF', group: 'File', icon: 'M6 3h9l4 4v14H6zM8 17l3-4 2 2 2-2 2 4zM10 9h.01' },
  { id: 'bookmarks', name: 'Bookmarks', summary: 'Add or edit the bookmark list', action: 'Save bookmarks', group: 'File', icon: 'M7 3h10v18l-5-4-5 4z' },
  { id: 'compress', name: 'Compress', summary: 'Make the file smaller', action: 'Compress file', group: 'File', icon: 'M12 3v6M9 6l3 3 3-3M12 21v-6M9 18l3-3 3 3M4 12h16' },
  { id: 'metadata', name: 'Document details', summary: 'Edit title, author and keywords', action: 'Save details', group: 'File', icon: 'M4 4h9l7 7-9 9-7-7zM8.5 8.5h.01' },
];

export const GROUPS: ToolInfo['group'][] = ['Fill, sign & edit', 'Pages', 'Add to pages', 'Security', 'File'];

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

/**
 * Load a picture and, for a signature, cut away the empty space around the ink
 * so it can be placed by its real edges. Always ends up as PNG.
 */
export async function trimPicture(url: string, trim: boolean): Promise<{ src: string; width: number; height: number }> {
  const picture = new Image();
  picture.src = url;
  await picture.decode();
  if (url.startsWith('blob:')) URL.revokeObjectURL(url);
  // More detail than this cannot be seen at the size a picture is placed.
  const shrink = Math.min(1, 2000 / Math.max(picture.naturalWidth, picture.naturalHeight));
  const canvas = document.createElement('canvas');
  canvas.width = Math.max(1, Math.round(picture.naturalWidth * shrink));
  canvas.height = Math.max(1, Math.round(picture.naturalHeight * shrink));
  const context = canvas.getContext('2d');
  if (!context) throw new Error('No canvas');
  context.drawImage(picture, 0, 0, canvas.width, canvas.height);
  if (!trim) return { src: canvas.toDataURL('image/png'), width: canvas.width, height: canvas.height };

  const { data } = context.getImageData(0, 0, canvas.width, canvas.height);
  let [left, top, right, bottom] = [canvas.width, canvas.height, 0, 0];
  for (let y = 0; y < canvas.height; y += 1) {
    for (let x = 0; x < canvas.width; x += 1) {
      if (data[(y * canvas.width + x) * 4 + 3] === 0) continue;
      left = Math.min(left, x);
      right = Math.max(right, x);
      top = Math.min(top, y);
      bottom = Math.max(bottom, y);
    }
  }
  const width = Math.max(right - left + 1, 1);
  const height = Math.max(bottom - top + 1, 1);
  const cut = document.createElement('canvas');
  cut.width = width;
  cut.height = height;
  cut.getContext('2d')?.drawImage(canvas, left, top, width, height, 0, 0, width, height);
  return { src: cut.toDataURL('image/png'), width, height };
}

/** A data URL back to a file, without fetch(): the page's security policy
 *  does not allow connections to data: addresses. */
export function dataUrlToBlob(url: string): Blob {
  const [head, body] = url.split(',');
  const bytes = Uint8Array.from(atob(body), (char) => char.charCodeAt(0));
  return new Blob([bytes], { type: /data:([^;]+)/.exec(head)?.[1] ?? 'image/png' });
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
