/**
 * Shared API contract types for the enterprise multi-document QA platform.
 * These mirror the backend's locked OpenAPI contract.
 */

export interface Citation {
  document_id: string;
  document_name: string;
  page_number: number | null;
  chunk_id: string;
  /** First ~200 chars of the cited chunk. */
  snippet: string;
  /** Retrieval similarity score in the 0..1 range. */
  score: number;
}

export interface DocumentMeta {
  id: string;
  filename: string;
  file_type: string; // "pdf" | "docx"
  upload_date: string; // ISO 8601
  chunk_count: number;
  size_bytes: number;
  status: "processing" | "ready" | "failed";
}

export interface SessionMeta {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  message_count: number;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  created_at: string;
  citations: Citation[];
}

export interface Usage {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
}

export interface Verification {
  score: number;
  passed: boolean;
}

/* ------------------------------------------------------------------ */
/* Endpoint payload shapes                                             */
/* ------------------------------------------------------------------ */

export interface HealthStatus {
  status: string;
  version: string;
  uptime_seconds: number;
  checks: {
    postgres: boolean;
    qdrant: boolean;
  };
}

export interface UploadResponse {
  success: boolean;
  documents_processed: number;
  documents: DocumentMeta[];
  job_id?: string;
}

export interface DocumentsResponse {
  documents: DocumentMeta[];
}

export interface Chunk {
  chunk_id: string;
  page_number: number;
  start_page: number;
  end_page: number;
  chunk_index: number;
  text: string;
  token_count: number;
}

export interface ChunksResponse {
  chunks: Chunk[];
}

export interface SessionsResponse {
  sessions: SessionMeta[];
}

export interface SessionResponse {
  session: SessionMeta;
}

export interface DeleteSessionResponse {
  success: boolean;
}

export interface DeleteDocumentResponse {
  success: boolean;
  deleted_vectors: number;
}

export interface MessagesResponse {
  messages: ChatMessage[];
}

export interface ChatRequestBody {
  query: string;
  session_id?: string;
  top_k?: number;
}

export interface ChatResponse {
  session_id: string;
  answer: string;
  citations: Citation[];
  context_found: boolean;
  verification: Verification;
  usage: Usage;
  latency_ms: number;
}

export interface RetrievedSource {
  document_name: string;
  page_number: number | null;
  score: number;
}

export interface StreamMeta {
  session_id: string;
  context_found: boolean;
  retrieved: RetrievedSource[];
}

export interface StreamDelta {
  text: string;
}

export interface StreamCitations {
  citations: Citation[];
}

export interface StreamDone {
  session_id: string;
  usage: Usage;
  latency_ms: number;
  verification: Verification;
}

export interface StreamErrorEvent {
  message: string;
  code: string;
}

export type JobStatus = "pending" | "running" | "completed" | "failed";

export interface JobInfo {
  job_id: string;
  status: JobStatus;
  processed: number;
  total: number;
  documents: DocumentMeta[];
  error?: string;
}

export type JobSocketMessageType = "job.progress" | "job.completed" | "job.failed";

export interface JobSocketMessage {
  type: JobSocketMessageType;
  job_id: string;
  processed?: number;
  total?: number;
  error?: string;
}

export interface AdminStats {
  documents: number;
  chunks: number;
  sessions: number;
  messages: number;
  collections: number;
}

export interface RecreateCollectionResponse {
  success: boolean;
  recreated: boolean;
}

/** Error body returned by the backend for every non-2xx response. */
export interface ApiErrorBody {
  detail: string;
  code?: string;
  request_id?: string;
}

/* ------------------------------------------------------------------ */
/* Frontend-local view models                                          */
/* ------------------------------------------------------------------ */

/**
 * A chat message enriched with display-only metadata that is available
 * while the answer is produced live (it is not persisted by the backend,
 * so restored history messages simply omit these fields).
 */
export interface UiChatMessage extends ChatMessage {
  context_found?: boolean;
  verification?: Verification;
  usage?: Usage;
  latency_ms?: number;
  retrieved?: RetrievedSource[];
}

/** Lazily-resolved citation target for the source preview panel. */
export interface SourceTarget {
  documentId: string;
  documentName: string;
  chunkId: string;
  pageNumber: number | null;
}

export type MainView = "chat" | "documents" | "admin";
