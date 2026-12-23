import { useEffect, useState } from 'react';
import type { PDFDocumentProxy } from 'pdfjs-dist';
import { pdfjs } from './usePdfViewer';

/** Open a local file with pdf.js. Null until ready, or if it cannot be drawn. */
export function usePdfDocument(file: File | null): PDFDocumentProxy | null {
  const [doc, setDoc] = useState<PDFDocumentProxy | null>(null);

  useEffect(() => {
    setDoc(null);
    if (!file) return;
    let cancelled = false;
    let task: ReturnType<typeof pdfjs.getDocument> | null = null;
    void file.arrayBuffer().then((data) => {
      if (cancelled) return;
      task = pdfjs.getDocument({ data });
      task.promise.then((opened) => !cancelled && setDoc(opened)).catch(() => undefined);
    });
    return () => {
      cancelled = true;
      void task?.destroy();
    };
  }, [file]);

  return doc;
}
