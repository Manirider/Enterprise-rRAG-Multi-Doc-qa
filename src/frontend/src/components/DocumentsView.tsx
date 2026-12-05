import { useEffect, useState } from "react";
import { useDocuments } from "../hooks/useDocuments";
import type { JobState } from "../hooks/useJobsSocket";
import type { DocumentMeta } from "../types";
import { DocumentList } from "./DocumentList";
import { SourcePreview } from "./SourcePreview";
import { UploadDropzone } from "./UploadDropzone";
import { useToast } from "./Toast";

export interface DocumentsViewProps {
  /** Tracks background jobs returned by `?background=true` uploads. */
  onJobStarted: (jobId: string) => void;
  /** Currently active job (null when idle); used to refresh on completion. */
  activeJob: JobState | null;
}

/**
 * Documents view: drag & drop upload (foreground or background), the corpus
 * table with per-document actions, and an expanding chunk viewer panel.
 */
export function DocumentsView({ onJobStarted, activeJob }: DocumentsViewProps) {
  const documentsApi = useDocuments();
  const toast = useToast();
  const [background, setBackground] = useState(true);
  const [viewing, setViewing] = useState<DocumentMeta | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);

  const jobStatus = activeJob?.status;
  const jobId = activeJob?.jobId;
  const reload = documentsApi.reload;

  // Refresh the corpus when a background job finishes while this view is open.
  useEffect(() => {
    if (jobStatus === "completed") void reload();
  }, [jobStatus, jobId, reload]);

  const handleUpload = (files: File[], useBackground: boolean) => {
    void documentsApi
      .upload(files, useBackground)
      .then((result) => {
        if (result.job_id) {
          onJobStarted(result.job_id);
          toast.push(
            `${result.documents_processed} file(s) queued for background processing.`,
            "success",
          );
        } else {
          toast.push(`${result.documents_processed} file(s) ingested successfully.`, "success");
        }
      })
      .catch((error: unknown) => {
        toast.push(error instanceof Error ? error.message : "Upload failed.", "error");
      });
  };

  const handleDelete = (document: DocumentMeta) => {
    setDeletingId(document.id);
    void documentsApi
      .remove(document.id)
      .then(() => {
        toast.push(`Deleted "${document.filename}".`, "success");
        if (viewing?.id === document.id) setViewing(null);
      })
      .catch((error: unknown) => {
        toast.push(error instanceof Error ? error.message : "Delete failed.", "error");
      })
      .finally(() => setDeletingId(null));
  };

  return (
    <div className="view documents-view">
      <div className="view__header">
        <div>
          <h1 className="view__title">Documents</h1>
          <p className="view__subtitle">
            {documentsApi.documents.length} document
            {documentsApi.documents.length === 1 ? "" : "s"} in the knowledge base
          </p>
        </div>
        <button
          type="button"
          className="btn btn--ghost"
          onClick={() => void documentsApi.reload()}
          disabled={documentsApi.loading}
          aria-label="Refresh document list"
        >
          ↻ Refresh
        </button>
      </div>

      <div className={`documents-layout${viewing ? " documents-layout--with-source" : ""}`}>
        <div className="documents-main">
          <UploadDropzone
            onUpload={handleUpload}
            disabled={documentsApi.uploading}
            progress={documentsApi.uploadProgress}
            background={background}
            onBackgroundChange={setBackground}
          />

          <DocumentList
            documents={documentsApi.documents}
            loading={documentsApi.loading}
            error={documentsApi.error}
            deletingId={deletingId}
            onDelete={handleDelete}
            onViewChunks={setViewing}
            onRetry={() => void documentsApi.reload()}
          />
        </div>

        {viewing ? (
          <SourcePreview
            documentId={viewing.id}
            documentName={viewing.filename}
            onClose={() => setViewing(null)}
          />
        ) : null}
      </div>
    </div>
  );
}
