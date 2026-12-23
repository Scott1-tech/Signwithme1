import { useState } from 'react';

interface Props {
  multiple?: boolean;
  compact?: boolean;
  onFiles: (files: File[]) => void;
}

export function FileDrop({ multiple = false, compact = false, onFiles }: Props) {
  const [over, setOver] = useState(false);
  const accept = (list: FileList | null) => {
    const files = Array.from(list ?? []);
    if (files.length > 0) onFiles(multiple ? files : files.slice(0, 1));
  };

  return (
    <label
      className={`drop${over ? ' drop--over' : ''}${compact ? ' drop--compact' : ''}`}
      onDragOver={(event) => {
        event.preventDefault();
        setOver(true);
      }}
      onDragLeave={() => setOver(false)}
      onDrop={(event) => {
        event.preventDefault();
        setOver(false);
        accept(event.dataTransfer.files);
      }}
    >
      <input
        type="file"
        accept="application/pdf,.pdf"
        multiple={multiple}
        onChange={(event) => {
          accept(event.target.files);
          event.target.value = '';
        }}
      />
      <strong>{compact ? 'Add more PDFs' : multiple ? 'Choose PDF files' : 'Choose a PDF'}</strong>
      <span>or drop {multiple ? 'them' : 'it'} here</span>
    </label>
  );
}
