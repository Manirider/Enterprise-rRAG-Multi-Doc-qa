import { useCallback, useEffect, useRef, useState } from "react";
import { api, describeError } from "../api/client";
import type { DocumentMeta } from "../types";

export interface UploadProgress {
  /** One row per file in the batch (a single multipart request). */
  fileNames: string[];
  /** 0..1, or null when progress cannot be computed (indeterminate). */
  fraction: number | null;
}

export interface UseDocumentsResult {
  documents: DocumentMeta[];
  loading: boolean;
  error: string | null;
  uploading: boolean;
  uploadProgress: UploadProgress | null;
  reload: () => Promise<void>;
  /**
   * Uploads files. Resolves with the backend response (which may contain a
   * `job_id` for background processing) and refreshes the document list.
   * Throws ApiError on failure; the caller is responsible for toasts.
   */
  upload: (files: File[], background: boolean) => Promise<{
    documents_processed: number;
    job_id?: string;
  }>;
  remove: (id: string) => Promise<void>;
}

/** Manages the document corpus: listing, upload (with progress) and deletion. */
export function useDocuments(): UseDocumentsResult {
  const [documents, setDocuments] = useState<DocumentMeta[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadProgress, setUploadProgress] = useState<UploadProgress | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const reload = useCallback(async () => {
    try {
      const response = await api.getDocuments();
      if (!mountedRef.current) return;
      setDocuments(response.documents);
      setError(null);
    } catch (err) {
      if (!mountedRef.current) return;
      setError(describeError(err));
    } finally {
      if (mountedRef.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  const upload = useCallback(
    async (files: File[], background: boolean) => {
      setUploading(true);
      const fileNames = files.map((file) => file.name);
      setUploadProgress({ fileNames, fraction: null });
      try {
        const response = await api.uploadFiles(files, {
          background,
          onProgress: (fraction) => setUploadProgress({ fileNames, fraction }),
        });
        await reload();
        return { documents_processed: response.documents_processed, job_id: response.job_id };
      } finally {
        if (mountedRef.current) {
          setUploading(false);
          setUploadProgress(null);
        }
      }
    },
    [reload],
  );

  const remove = useCallback(
    async (id: string) => {
      await api.deleteDocument(id);
      await reload();
    },
    [reload],
  );

  return {
    documents,
    loading,
    error,
    uploading,
    uploadProgress,
    reload,
    upload,
    remove,
  };
}
