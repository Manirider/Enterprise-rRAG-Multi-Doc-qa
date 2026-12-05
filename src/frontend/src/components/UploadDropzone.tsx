import { useRef, useState } from "react";

export interface UploadDropzoneProps {
  onUpload: (files: File[], background: boolean) => void;
  disabled: boolean;
  progress: { fileNames: string[]; fraction: number | null } | null;
  background: boolean;
  onBackgroundChange: (value: boolean) => void;
}

const ACCEPTED = [".pdf", ".docx"];

function isAccepted(file: File): boolean {
  const lower = file.name.toLowerCase();
  return ACCEPTED.some((ext) => lower.endsWith(ext));
}

/**
 * Drag & drop upload zone with a hidden multi-file input.
 * Progress is indeterminate when the browser cannot report upload fractions.
 */
export function UploadDropzone({
  onUpload,
  disabled,
  progress,
  background,
  onBackgroundChange,
}: UploadDropzoneProps) {
  const [dragging, setDragging] = useState(false);
  const [rejection, setRejection] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const handleFiles = (fileList: FileList | null) => {
    if (!fileList || fileList.length === 0) return;
    const all = Array.from(fileList);
    const accepted = all.filter(isAccepted);
    const rejected = all.filter((file) => !isAccepted(file));
    setRejection(
      rejected.length > 0
        ? `Skipped ${rejected.length} file(s): only ${ACCEPTED.join(" and ")} are supported.`
        : null,
    );
    if (accepted.length > 0) onUpload(accepted, background);
    if (inputRef.current) inputRef.current.value = "";
  };

  return (
    <div className="dropzone-panel">
      <div
        className={`dropzone${dragging ? " dropzone--dragging" : ""}${disabled ? " dropzone--disabled" : ""}`}
        onDragOver={(event) => {
          event.preventDefault();
          if (!disabled) setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(event) => {
          event.preventDefault();
          setDragging(false);
          if (!disabled) handleFiles(event.dataTransfer.files);
        }}
      >
        <input
          ref={inputRef}
          type="file"
          multiple
          accept=".pdf,.docx"
          className="visually-hidden"
          id="document-upload"
          disabled={disabled}
          onChange={(event) => handleFiles(event.target.files)}
        />
        <div className="dropzone__icon" aria-hidden="true">
          ⬆
        </div>
        <p className="dropzone__title">
          {disabled && progress
            ? `Uploading ${progress.fileNames.length} file${progress.fileNames.length === 1 ? "" : "s"}…`
            : "Drag & drop PDF or DOCX files"}
        </p>
        <p className="dropzone__hint">
          or{" "}
          <label
            htmlFor="document-upload"
            className={`dropzone__browse${disabled ? " dropzone__browse--disabled" : ""}`}
          >
            browse your computer
          </label>
        </p>

        {disabled && progress ? (
          <ul className="dropzone__progress-list" aria-label="Upload progress">
            {progress.fileNames.map((name, index) => {
              const percent = progress.fraction !== null ? Math.round(progress.fraction * 100) : null;
              return (
                <li key={`${name}-${index}`} className="dropzone__progress-item">
                  <span className="dropzone__progress-name" title={name}>
                    {name}
                  </span>
                  <div
                    className={`progress progress--compact${percent === null ? " progress--indeterminate" : ""}`}
                    role="progressbar"
                    aria-label={`Uploading ${name}`}
                    aria-valuemin={0}
                    aria-valuemax={100}
                    aria-valuenow={percent ?? undefined}
                  >
                    <div
                      className="progress__bar"
                      style={percent !== null ? { width: `${percent}%` } : undefined}
                    />
                  </div>
                  <span className="dropzone__progress-pct">
                    {percent !== null ? `${percent}%` : ""}
                  </span>
                </li>
              );
            })}
          </ul>
        ) : null}

        <div className="dropzone__options">
          <label className="switch">
            <input
              type="checkbox"
              checked={background}
              onChange={(event) => onBackgroundChange(event.target.checked)}
              disabled={disabled}
            />
            <span className="switch__track" aria-hidden="true">
              <span className="switch__thumb" />
            </span>
            <span className="switch__label">Background processing</span>
          </label>
          <span className="dropzone__limit">Max 5 min per upload · .pdf, .docx</span>
        </div>
      </div>

      {rejection ? (
        <p className="dropzone__rejection" role="alert">
          {rejection}
        </p>
      ) : null}
    </div>
  );
}
