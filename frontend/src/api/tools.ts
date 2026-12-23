import { ApiError, api, tokenStore } from './client';

export interface FormField {
  name: string;
  type: 'text' | 'choice' | 'checkbox' | 'radio';
  page: number;
  x: number;
  y: number;
  w: number;
  h: number;
  value: string;
  /** The value this box takes when ticked. */
  on: string | null;
  options: { value: string; label: string }[];
  multiline: boolean;
  max_length: number | null;
}

export interface TextLine {
  index: number;
  text: string;
  x: number;
  y: number;
  w: number;
  h: number;
  baseline: number;
  size: number;
  angle: number;
  family: 'serif' | 'sans' | 'mono';
  color: string;
  bold: boolean;
  italic: boolean;
}

export interface PdfInfo {
  encrypted: boolean;
  page_count: number | null;
  size: number;
  has_form?: boolean;
  digitally_signed?: boolean;
  bookmarks?: number;
  outline?: { title: string; page: number; level: number }[];
  fields?: FormField[];
  metadata?: {
    title: string;
    author: string;
    subject: string;
    keywords: string;
    creator: string;
    producer: string;
    created: string | null;
    modified: string | null;
  };
}

export interface ToolOutput {
  blob: Blob;
  filename: string;
  pageCount: number;
  originalSize: number;
  notice: string | null;
}

export const toolsApi = {
  inspect: (file: File) => {
    const form = new FormData();
    form.append('file', file);
    return api.upload<PdfInfo>('/api/tools/inspect', form);
  },

  find: (file: File, text: string) => {
    const form = new FormData();
    form.append('file', file);
    form.append('text', text);
    return api.upload<{ matches: { page: number; x: number; y: number; w: number; h: number }[] }>('/api/tools/find', form);
  },

  text: (file: File, page: number) => {
    const form = new FormData();
    form.append('file', file);
    form.append('page', String(page));
    return api.upload<{ lines: TextLine[]; scan: boolean }>('/api/tools/text', form);
  },

  /** Tools answer with the finished file itself, so this bypasses the JSON client. */
  run: async (
    tool: string,
    files: File[],
    options: Record<string, unknown>,
    image?: File | null,
    images: Blob[] = [],
  ): Promise<ToolOutput> => {
    const form = new FormData();
    files.forEach((file) => form.append('files', file));
    form.append('options', JSON.stringify(options));
    if (image) form.append('image', image);
    images.forEach((picture, index) => form.append('images', picture, `picture-${index}.png`));

    const token = tokenStore.get();
    const response = await fetch(`/api/tools/${tool}`, {
      method: 'POST',
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      body: form,
    });
    if (!response.ok) {
      const data = (await response.json().catch(() => ({}))) as { error?: string; message?: string };
      const fallback =
        response.status === 413 ? 'Those files are too large.' : `Something went wrong (${response.status}).`;
      throw new ApiError(response.status, data.error ?? 'tool_failed', data.message ?? fallback);
    }
    const header = (name: string) => response.headers.get(name) ?? '';
    const encoded = /filename\*=UTF-8''([^;]+)/.exec(header('content-disposition'))?.[1];
    return {
      blob: await response.blob(),
      filename: encoded ? decodeURIComponent(encoded) : `${tool}.pdf`,
      pageCount: Number(header('x-page-count')),
      originalSize: Number(header('x-original-size')),
      notice: header('x-notice') ? decodeURIComponent(header('x-notice')) : null,
    };
  },
};
