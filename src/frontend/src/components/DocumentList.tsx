import { useState } from "react";
import type { DocumentMeta } from "../types";
import { ConfirmModal } from "./Modal";

export interface DocumentListProps {
  documents: DocumentMeta[];
  loading: boolean;
  error: string | null;
  deletingId: string | null;
  onDelete: (document: DocumentMeta) => void;
  onViewChunks: (document: DocumentMeta) => void;
  onRetry: () => void;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB"];
  let value = bytes / 1024;
  let unitIndex = 0;
  while (value >= 1024 && unitIndex < units.length - 1) {
    value /= 1024;
    unitIndex += 1;
  }
  return `${value.toFixed(value >= 10 ? 0 : 1)} ${units[unitIndex]}`;
}

function formatDate(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

const STATUS_LABEL: Record<DocumentMeta["status"], string> = {
  processing: "Processing",
  ready: "Ready",
  failed: "Failed",
};

/** Table of ingested documents with status, metadata, chunk viewer and delete. */
export function DocumentList({
  documents,
  loading,
  error,
  deletingId,
  onDelete,
  onViewChunks,
  onRetry,
}: DocumentListProps) {
  const [pendingDelete, setPendingDelete] = useState<DocumentMeta | null>(null);

  if (loading && documents.length === 0) {
    return (
      <div className="doc-table" aria-busy="true" aria-label="Loading documents">
        {[0, 1, 2].map((index) => (
          <div key={index} className="doc-row doc-row--skeleton">
            <div className="skeleton skeleton--line" />
          </div>
        ))}
      </div>
    );
  }

  if (error && documents.length === 0) {
    return (
      <div className="inline-error" role="alert">
        <p>{error}</p>
        <button type="button" className="btn btn--ghost btn--small" onClick={onRetry}>
          Retry
        </button>
      </div>
    );
  }

  if (documents.length === 0) {
    return (
      <div className="empty-state">
        <div className="empty-state__mark" aria-hidden="true">
          📄
        </div>
        <p className="empty-state__title">No documents yet</p>
        <p className="empty-state__text">
          Upload PDF or DOCX files above to build your knowledge base.
        </p>
      </div>
    );
  }

  return (
    <>
      <div className="doc-table" role="table" aria-label="Ingested documents">
        <div className="doc-row doc-row--head" role="row">
          <span role="columnheader">Name</span>
          <span role="columnheader">Type</span>
          <span role="columnheader">Chunks</span>
          <span role="columnheader">Size</span>
          <span role="columnheader">Uploaded</span>
          <span role="columnheader">Status</span>
          <span role="columnheader" className="visually-hidden">
            Actions
          </span>
        </div>
        {documents.map((document) => (
          <div
            key={document.id}
            className={`doc-row${deletingId === document.id ? " doc-row--deleting" : ""}`}
            role="row"
          >
            <span className="doc-row__name" role="cell" title={document.filename}>
              {document.filename}
            </span>
            <span role="cell">
              <span className={`badge badge--${document.file_type === "pdf" ? "accent" : "info"}`}>
                {document.file_type.toUpperCase()}
              </span>
            </span>
            <span role="cell">{document.chunk_count.toLocaleString()}</span>
            <span role="cell">{formatBytes(document.size_bytes)}</span>
            <span role="cell" className="doc-row__date">
              {formatDate(document.upload_date)}
            </span>
            <span role="cell">
              <span
                className={`badge badge--${
                  document.status === "ready"
                    ? "success"
                    : document.status === "processing"
                      ? "warning"
                      : "danger"
                }`}
              >
                {STATUS_LABEL[document.status]}
              </span>
            </span>
            <span role="cell" className="doc-row__actions">
              <button
                type="button"
                className="btn btn--ghost btn--small"
                onClick={() => onViewChunks(document)}
                aria-label={`View chunks of ${document.filename}`}
              >
                Chunks
              </button>
              <button
                type="button"
                className="btn btn--danger-ghost btn--small"
                onClick={() => setPendingDelete(document)}
                disabled={deletingId === document.id}
                aria-label={`Delete ${document.filename}`}
              >
                {deletingId === document.id ? "Deleting…" : "Delete"}
              </button>
            </span>
          </div>
        ))}
      </div>

      <ConfirmModal
        open={pendingDelete !== null}
        title="Delete document"
        message={
          pendingDelete
            ? `"${pendingDelete.filename}" and its ${pendingDelete.chunk_count} chunk(s) will be permanently removed from the index.`
            : ""
        }
        confirmLabel="Delete"
        onConfirm={() => {
          if (pendingDelete !== null) onDelete(pendingDelete);
          setPendingDelete(null);
        }}
        onCancel={() => setPendingDelete(null)}
      />
    </>
  );
}
