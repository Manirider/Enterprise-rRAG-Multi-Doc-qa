import { useEffect, useRef, useState } from "react";
import { api, describeError } from "../api/client";
import type { Chunk } from "../types";

export interface SourcePreviewProps {
  documentId: string;
  documentName: string;
  /** When set, the matching chunk is highlighted and scrolled into view. */
  highlightChunkId?: string;
  pageNumber?: number | null;
  onClose: () => void;
}

interface PreviewState {
  chunks: Chunk[];
  loading: boolean;
  error: string | null;
}

/**
 * Right-hand source panel: lazily fetches the document's chunks once,
 * highlights the cited chunk and shows its page number, token count and text.
 */
export function SourcePreview({
  documentId,
  documentName,
  highlightChunkId,
  pageNumber,
  onClose,
}: SourcePreviewProps) {
  const [state, setState] = useState<PreviewState>({ chunks: [], loading: true, error: null });
  const highlightRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let cancelled = false;
    setState({ chunks: [], loading: true, error: null });
    api
      .getChunks(documentId)
      .then((response) => {
        if (!cancelled) setState({ chunks: response.chunks, loading: false, error: null });
      })
      .catch((error: unknown) => {
        if (!cancelled) setState({ chunks: [], loading: false, error: describeError(error) });
      });
    return () => {
      cancelled = true;
    };
  }, [documentId]);

  useEffect(() => {
    if (highlightChunkId && state.chunks.length > 0) {
      highlightRef.current?.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }, [highlightChunkId, state.chunks]);

  return (
    <aside className="source-preview" aria-label={`Source preview: ${documentName}`}>
      <header className="source-preview__header">
        <div className="source-preview__heading">
          <span className="source-preview__eyebrow">Source</span>
          <h2 className="source-preview__title" title={documentName}>
            {documentName}
          </h2>
          {pageNumber !== null && pageNumber !== undefined ? (
            <span className="badge badge--accent">Page {pageNumber}</span>
          ) : null}
        </div>
        <button
          type="button"
          className="icon-button"
          onClick={onClose}
          aria-label="Close source preview"
        >
          ×
        </button>
      </header>

      <div className="source-preview__body">
        {state.loading ? (
          <div className="source-preview__loading" aria-live="polite">
            <span className="sr-status">Loading chunks…</span>
            {[0, 1, 2].map((index) => (
              <div key={index} className="skeleton skeleton--block" />
            ))}
          </div>
        ) : state.error ? (
          <div className="inline-error" role="alert">
            <p>{state.error}</p>
            <button type="button" className="btn btn--ghost btn--small" onClick={onClose}>
              Dismiss
            </button>
          </div>
        ) : state.chunks.length === 0 ? (
          <p className="empty-state__text">This document has no chunks yet.</p>
        ) : (
          state.chunks.map((chunk) => {
            const highlighted = chunk.chunk_id === highlightChunkId;
            return (
              <div
                key={chunk.chunk_id}
                ref={highlighted ? highlightRef : undefined}
                className={`chunk-card${highlighted ? " chunk-card--highlighted" : ""}`}
              >
                <div className="chunk-card__meta">
                  <span className="badge badge--accent">
                    {chunk.page_number > 0 ? `p. ${chunk.page_number}` : "—"}
                  </span>
                  <span className="chunk-card__index">chunk {chunk.chunk_index + 1}</span>
                  <span className="chunk-card__tokens">{chunk.token_count} tok</span>
                  {highlighted ? <span className="badge badge--success">Cited</span> : null}
                </div>
                <p className="chunk-card__text">{chunk.text}</p>
              </div>
            );
          })
        )}
      </div>
    </aside>
  );
}
