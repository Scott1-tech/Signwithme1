import { useEffect, useRef, useState } from 'react';
import type { PDFDocumentProxy } from 'pdfjs-dist';

interface Props {
  doc: PDFDocumentProxy;
  page: number;
  /** Extra clockwise turn, on top of the page's own rotation. */
  rotate?: number;
  width?: number;
}

/** One page, drawn small, and only once it scrolls into view. */
export function PageThumb({ doc, page, rotate = 0, width = 116 }: Props) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (entry.isIntersecting) {
          setVisible(true);
          observer.disconnect();
        }
      },
      { rootMargin: '300px' },
    );
    observer.observe(canvas);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!visible || !canvas) return;
    let cancelled = false;
    let render: { cancel: () => void } | null = null;
    void (async () => {
      try {
        const source = await doc.getPage(page);
        if (cancelled) return;
        const rotation = (source.rotate + rotate) % 360;
        const natural = source.getViewport({ scale: 1, rotation });
        const ratio = Math.min(window.devicePixelRatio || 1, 2);
        const fit = Math.min(width / natural.width, (width * 1.3) / natural.height);
        const viewport = source.getViewport({ scale: fit * ratio, rotation });
        canvas.width = Math.floor(viewport.width);
        canvas.height = Math.floor(viewport.height);
        canvas.style.width = `${natural.width * fit}px`;
        canvas.style.height = `${natural.height * fit}px`;
        const context = canvas.getContext('2d');
        if (!context) return;
        const task = source.render({ canvasContext: context, viewport });
        render = task;
        await task.promise;
      } catch {
        /* cancelled, or a page pdf.js cannot draw: the number still shows */
      }
    })();
    return () => {
      cancelled = true;
      render?.cancel();
    };
  }, [doc, page, rotate, visible, width]);

  return <canvas ref={canvasRef} className="thumb__canvas" aria-hidden="true" />;
}
