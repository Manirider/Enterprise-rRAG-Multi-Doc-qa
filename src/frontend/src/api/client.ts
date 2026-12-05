/**
 * Typed HTTP client for the enterprise multi-document QA backend.
 *
 * Responsibilities:
 *  - single place that knows the base URL, auth headers and timeouts
 *  - consistent ApiError translation of the backend's `{detail, code, request_id}` shape
 *  - typed function per endpoint (see the exported `api` object)
 */
import type {
  AdminStats,
  ApiErrorBody,
  ChatRequestBody,
  ChatResponse,
  ChunksResponse,
  DeleteDocumentResponse,
  DeleteSessionResponse,
  DocumentsResponse,
  HealthStatus,
  JobInfo,
  MessagesResponse,
  RecreateCollectionResponse,
  SessionResponse,
  SessionsResponse,
  UploadResponse,
} from "../types";
import { consumeSSE } from "./sse";

/* ------------------------------------------------------------------ */
/* Environment                                                         */
/* ------------------------------------------------------------------ */

const DEFAULT_LOCAL_BASE_URL = "http://localhost:8000";

function resolveApiBase(): string {
  const configured = import.meta.env.VITE_API_BASE_URL;
  if (configured !== undefined) {
    return configured.trim().replace(/\/+$/, "");
  }
  if (typeof window !== "undefined") {
    const host = window.location.hostname;
    if (host !== "localhost" && host !== "127.0.0.1" && host !== "[::1]") {
      // Deployed origins without an explicit VITE_API_BASE_URL use same-origin `/api/*`.
      return "";
    }
  }
  return DEFAULT_LOCAL_BASE_URL;
}

/** Base URL of the backend, without a trailing slash (empty string = same origin). */
export const API_BASE = resolveApiBase();

/** WebSocket base URL derived from API_BASE (`http(s)://` -> `ws(s)://`). */
export const WS_BASE = API_BASE
  ? `${API_BASE.replace(/^http/, "ws")}/ws/jobs`
  : typeof window !== "undefined"
    ? `${window.location.protocol === "https:" ? "wss:" : "ws:"}//${window.location.host}/ws/jobs`
    : "ws://localhost:8000/ws/jobs";

const API_KEY = import.meta.env.VITE_API_KEY;
const ADMIN_KEY = import.meta.env.VITE_ADMIN_KEY;

const DEFAULT_TIMEOUT_MS = 30_000;
const UPLOAD_TIMEOUT_MS = 5 * 60_000;
const STREAM_TIMEOUT_MS = 5 * 60_000;

/* ------------------------------------------------------------------ */
/* Error type                                                          */
/* ------------------------------------------------------------------ */

/** Error thrown for every failed request (HTTP error, timeout or network failure). */
export class ApiError extends Error {
  readonly status: number;
  readonly code?: string;
  readonly requestId?: string;

  constructor(message: string, status: number, code?: string, requestId?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.requestId = requestId;
  }
}

/**
 * Type guard for the backend's error body.
 * JSON parsing yields `unknown`; this is the single documented cast point.
 */
export function isApiErrorBody(value: unknown): value is ApiErrorBody {
  if (typeof value !== "object" || value === null) return false;
  const candidate = value as Record<string, unknown>;
  if (typeof candidate.detail !== "string") return false;
  if (candidate.code !== undefined && typeof candidate.code !== "string") return false;
  if (candidate.request_id !== undefined && typeof candidate.request_id !== "string") {
    return false;
  }
  return true;
}

/** Human-readable message for any thrown value. */
export function describeError(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) return error.message;
  return "An unexpected error occurred.";
}

/** True when the error is an intentional cancellation (navigation / session switch). */
export function isAbortError(error: unknown): boolean {
  return error instanceof Error && error.name === "AbortError";
}

async function toApiError(response: Response): Promise<ApiError> {
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    body = undefined;
  }
  if (isApiErrorBody(body)) {
    return new ApiError(body.detail, response.status, body.code, body.request_id);
  }
  return new ApiError(`Request failed with status ${response.status}.`, response.status);
}

/* ------------------------------------------------------------------ */
/* Core request machinery                                              */
/* ------------------------------------------------------------------ */

function buildHeaders(options: { json?: boolean; admin?: boolean; stream?: boolean } = {}): Headers {
  const headers = new Headers();
  headers.set("Accept", options.stream ? "text/event-stream" : "application/json");
  if (options.json) headers.set("Content-Type", "application/json");
  if (API_KEY) headers.set("X-API-Key", API_KEY);
  if (options.admin && ADMIN_KEY) headers.set("X-Admin-Key", ADMIN_KEY);
  return headers;
}

interface RequestOptions {
  method?: "GET" | "POST" | "DELETE";
  body?: unknown;
  admin?: boolean;
  timeoutMs?: number;
  signal?: AbortSignal;
}

/**
 * Runs a JSON request with timeout, auth headers and error translation.
 * Throws ApiError for non-2xx responses, timeouts and network failures.
 */
async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const onExternalAbort = () => controller.abort();
  options.signal?.addEventListener("abort", onExternalAbort, { once: true });

  try {
    const response = await fetch(`${API_BASE}${path}`, {
      method: options.method ?? "GET",
      headers: buildHeaders({ json: options.body !== undefined, admin: options.admin }),
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      signal: controller.signal,
    });
    if (!response.ok) throw await toApiError(response);
    if (response.status === 204) return undefined as T;
    // Response.json() is `any` in lib.dom; narrowing through `unknown` keeps the
    // contract assertion explicit at the single parse boundary.
    const payload: unknown = await response.json();
    return payload as T;
  } catch (error) {
    throw translateNetworkError(error, options.signal, timeoutMs);
  } finally {
    clearTimeout(timer);
    options.signal?.removeEventListener("abort", onExternalAbort);
  }
}

function translateNetworkError(error: unknown, external: AbortSignal | undefined, timeoutMs: number): unknown {
  if (error instanceof ApiError) return error;
  if (isAbortError(error)) {
    if (external?.aborted) return error; // caller cancelled deliberately
    const seconds = Math.round(timeoutMs / 1000);
    return new ApiError(`Request timed out after ${seconds}s.`, 0, "timeout");
  }
  if (error instanceof TypeError) {
    return new ApiError(
      "Cannot reach the API server. Check that the backend is running and reachable.",
      0,
      "network",
    );
  }
  return error;
}

/* ------------------------------------------------------------------ */
/* Upload (XHR, so we can surface progress)                            */
/* ------------------------------------------------------------------ */

export interface UploadOptions {
  background?: boolean;
  signal?: AbortSignal;
  /**0..1 upload progress, or null when the browser cannot compute it. */
  onProgress?: (fraction: number | null) => void;
}

function uploadFiles(files: File[], options: UploadOptions = {}): Promise<UploadResponse> {
  const { background = false, signal, onProgress } = options;
  return new Promise<UploadResponse>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const url = `${API_BASE}/api/upload${background ? "?background=true" : ""}`;
    xhr.open("POST", url, true);
    xhr.timeout = UPLOAD_TIMEOUT_MS;
    xhr.responseType = "text";

    const headers = buildHeaders();
    headers.forEach((value, key) => xhr.setRequestHeader(key, value));

    const cleanup = () => signal?.removeEventListener("abort", onExternalAbort);
    const onExternalAbort = () => xhr.abort();

    xhr.upload.onprogress = (event) => {
      onProgress?.(event.lengthComputable ? event.loaded / event.total : null);
    };
    xhr.onload = () => {
      cleanup();
      let payload: unknown;
      try {
        payload = JSON.parse(xhr.responseText) as unknown;
      } catch {
        payload = undefined;
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        onProgress?.(1);
        resolve(payload as UploadResponse);
        return;
      }
      if (isApiErrorBody(payload)) {
        reject(new ApiError(payload.detail, xhr.status, payload.code, payload.request_id));
        return;
      }
      reject(new ApiError(`Upload failed with status ${xhr.status}.`, xhr.status));
    };
    xhr.onerror = () => {
      cleanup();
      reject(
        new ApiError(
          "Cannot reach the API server. Check that the backend is running and reachable.",
          0,
          "network",
        ),
      );
    };
    xhr.ontimeout = () => {
      cleanup();
      reject(new ApiError("Upload timed out after 300s.", 0, "timeout"));
    };
    xhr.onabort = () => {
      cleanup();
      const abort = new Error("Upload aborted.");
      abort.name = "AbortError";
      reject(abort);
    };

    if (signal) {
      if (signal.aborted) {
        xhr.abort();
        return;
      }
      signal.addEventListener("abort", onExternalAbort, { once: true });
    }

    const form = new FormData();
    for (const file of files) form.append("files", file, file.name);
    xhr.send(form);
  });
}

/* ------------------------------------------------------------------ */
/* Streaming chat (POST + manual SSE parsing)                          */
/* ------------------------------------------------------------------ */

export interface StreamCallbacks {
  onMeta?: (payload: unknown) => void;
  onDelta?: (payload: unknown) => void;
  onCitations?: (payload: unknown) => void;
  onDone?: (payload: unknown) => void;
  onError?: (payload: unknown) => void;
}

/**
 * POSTs the chat query and consumes the SSE response body.
 * Payloads are handed to callbacks as `unknown`; callers narrow them with the
 * guards exported from `./sse`.
 */
async function streamChat(
  body: ChatRequestBody,
  callbacks: StreamCallbacks,
  signal?: AbortSignal,
): Promise<void> {
  const timeoutMs = STREAM_TIMEOUT_MS;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const onExternalAbort = () => controller.abort();
  signal?.addEventListener("abort", onExternalAbort, { once: true });

  try {
    const response = await fetch(`${API_BASE}/api/chat/stream`, {
      method: "POST",
      headers: buildHeaders({ json: true, stream: true }),
      body: JSON.stringify(body),
      signal: controller.signal,
    });
    if (!response.ok) throw await toApiError(response);
    await consumeSSE(response, ({ event, data }) => {
      let payload: unknown;
      try {
        payload = JSON.parse(data) as unknown;
      } catch {
        return; // ignore malformed frame rather than killing the stream
      }
      switch (event) {
        case "meta":
          callbacks.onMeta?.(payload);
          break;
        case "delta":
          callbacks.onDelta?.(payload);
          break;
        case "citations":
          callbacks.onCitations?.(payload);
          break;
        case "done":
          callbacks.onDone?.(payload);
          break;
        case "error":
          callbacks.onError?.(payload);
          break;
        default:
          break; // unknown event names are ignored
      }
    });
  } catch (error) {
    throw translateNetworkError(error, signal, timeoutMs);
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", onExternalAbort);
  }
}

/* ------------------------------------------------------------------ */
/* Endpoint functions                                                  */
/* ------------------------------------------------------------------ */

export const api = {
  getHealth: (signal?: AbortSignal): Promise<HealthStatus> =>
    request<HealthStatus>("/api/health", { signal, timeoutMs: 10_000 }),

  uploadFiles,

  getDocuments: (signal?: AbortSignal): Promise<DocumentsResponse> =>
    request<DocumentsResponse>("/api/documents", { signal }),

  getChunks: (documentId: string, signal?: AbortSignal): Promise<ChunksResponse> =>
    request<ChunksResponse>(`/api/documents/${encodeURIComponent(documentId)}/chunks`, { signal }),

  deleteDocument: (documentId: string, signal?: AbortSignal): Promise<DeleteDocumentResponse> =>
    request<DeleteDocumentResponse>(`/api/documents/${encodeURIComponent(documentId)}`, {
      method: "DELETE",
      signal,
    }),

  getSessions: (signal?: AbortSignal): Promise<SessionsResponse> =>
    request<SessionsResponse>("/api/sessions", { signal }),

  createSession: (title?: string, signal?: AbortSignal): Promise<SessionResponse> =>
    request<SessionResponse>("/api/sessions", {
      method: "POST",
      body: title ? { title } : {},
      signal,
    }),

  deleteSession: (sessionId: string, signal?: AbortSignal): Promise<DeleteSessionResponse> =>
    request<DeleteSessionResponse>(`/api/sessions/${encodeURIComponent(sessionId)}`, {
      method: "DELETE",
      signal,
    }),

  getMessages: (sessionId: string, signal?: AbortSignal): Promise<MessagesResponse> =>
    request<MessagesResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/messages`, { signal }),

  chat: (body: ChatRequestBody, signal?: AbortSignal): Promise<ChatResponse> =>
    request<ChatResponse>("/api/chat", { method: "POST", body, signal, timeoutMs: STREAM_TIMEOUT_MS }),

  streamChat,

  getJob: (jobId: string, signal?: AbortSignal): Promise<JobInfo> =>
    request<JobInfo>(`/api/jobs/${encodeURIComponent(jobId)}`, { signal }),

  getMetrics: (signal?: AbortSignal): Promise<string> =>
    requestText("/api/metrics", signal),

  getStats: (signal?: AbortSignal): Promise<AdminStats> =>
    request<AdminStats>("/api/stats", { admin: true, signal }),

  recreateCollection: (signal?: AbortSignal): Promise<RecreateCollectionResponse> =>
    request<RecreateCollectionResponse>("/api/admin/collection", {
      method: "DELETE",
      admin: true,
      signal,
    }),
};

/** Fetches a plain-text endpoint (Prometheus exposition format). */
async function requestText(path: string, signal?: AbortSignal): Promise<string> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), DEFAULT_TIMEOUT_MS);
  const onExternalAbort = () => controller.abort();
  signal?.addEventListener("abort", onExternalAbort, { once: true });
  try {
    const response = await fetch(`${API_BASE}${path}`, {
      headers: buildHeaders(),
      signal: controller.signal,
    });
    if (!response.ok) throw await toApiError(response);
    return await response.text();
  } catch (error) {
    throw translateNetworkError(error, signal, DEFAULT_TIMEOUT_MS);
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", onExternalAbort);
  }
}
