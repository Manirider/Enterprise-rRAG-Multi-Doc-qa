/**
 * Server-Sent Events helpers.
 *
 * The backend streams chat answers as SSE over a fetch POST response
 * (EventSource cannot POST), so we parse the body stream manually here.
 */
import type {
  StreamCitations,
  StreamDelta,
  StreamDone,
  StreamErrorEvent,
  StreamMeta,
} from "../types";

/** A single parsed SSE frame. */
export interface SseFrame {
  event: string;
  data: string;
}

/**
 * Consumes a fetch Response body as an SSE stream and invokes `onFrame`
 * for every complete frame.
 *
 * Handles: chunk boundaries (partial lines buffered across reads), CRLF and
 * CR line endings, multi-line `data:` fields (joined with "\n"), comment
 * keep-alive lines (": ...") and the trailing frame without a blank-line
 * terminator at end-of-stream.
 */
export async function consumeSSE(
  response: Response,
  onFrame: (frame: SseFrame) => void,
): Promise<void> {
  const body = response.body;
  if (!body) throw new Error("Streaming response has no body.");
  const reader = body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  let event = "message";
  let dataLines: string[] = [];

  const dispatch = (block: string) => {
    for (const rawLine of block.split(/\r?\n/)) {
      if (rawLine === "" || rawLine.startsWith(":")) continue;
      const colon = rawLine.indexOf(":");
      const field = colon === -1 ? rawLine : rawLine.slice(0, colon);
      let value = colon === -1 ? "" : rawLine.slice(colon + 1);
      if (value.startsWith(" ")) value = value.slice(1);
      if (field === "event") event = value;
      else if (field === "data") dataLines.push(value);
      // `id`, `retry` and unknown fields are intentionally ignored.
    }
    if (dataLines.length > 0) onFrame({ event, data: dataLines.join("\n") });
    event = "message";
    dataLines = [];
  };

  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split(/\r?\n\r?\n/);
      buffer = blocks.pop() ?? "";
      for (const block of blocks) dispatch(block);
    }
    buffer += decoder.decode();
    if (buffer.length > 0) dispatch(buffer);
  } finally {
    reader.releaseLock();
  }
}

/* ------------------------------------------------------------------ */
/* Payload guards                                                      */
/* ------------------------------------------------------------------ */

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

/**
 * Guards for the typed payloads of each SSE event. JSON frames arrive as
 * `unknown`; these narrow them without throwing (malformed frames degrade
 * to `null` and are skipped by the caller).
 */
export function asStreamMeta(value: unknown): StreamMeta | null {
  if (!isRecord(value)) return null;
  if (typeof value.session_id !== "string") return null;
  if (typeof value.context_found !== "boolean") return null;
  const retrieved = Array.isArray(value.retrieved) ? value.retrieved : [];
  return {
    session_id: value.session_id,
    context_found: value.context_found,
    retrieved: retrieved.filter(isRecord).flatMap((item) => {
      if (typeof item.document_name !== "string") return [];
      return [
        {
          document_name: item.document_name,
          page_number: typeof item.page_number === "number" ? item.page_number : null,
          score: typeof item.score === "number" ? item.score : 0,
        },
      ];
    }),
  };
}

export function asStreamDelta(value: unknown): StreamDelta | null {
  if (!isRecord(value) || typeof value.text !== "string") return null;
  return { text: value.text };
}

export function asStreamCitations(value: unknown): StreamCitations | null {
  if (!isRecord(value) || !Array.isArray(value.citations)) return null;
  return { citations: value.citations };
}

export function asStreamDone(value: unknown): StreamDone | null {
  if (!isRecord(value)) return null;
  if (typeof value.session_id !== "string") return null;
  const usage = isRecord(value.usage) ? value.usage : {};
  const verification = isRecord(value.verification) ? value.verification : {};
  return {
    session_id: value.session_id,
    latency_ms: typeof value.latency_ms === "number" ? value.latency_ms : 0,
    usage: {
      prompt_tokens: typeof usage.prompt_tokens === "number" ? usage.prompt_tokens : 0,
      completion_tokens: typeof usage.completion_tokens === "number" ? usage.completion_tokens : 0,
      total_tokens: typeof usage.total_tokens === "number" ? usage.total_tokens : 0,
    },
    verification: {
      score: typeof verification.score === "number" ? verification.score : 0,
      passed: verification.passed === true,
    },
  };
}

export function asStreamError(value: unknown): StreamErrorEvent | null {
  if (!isRecord(value)) return null;
  const message = typeof value.message === "string" ? value.message : "Stream failed.";
  const code = typeof value.code === "string" ? value.code : "stream_error";
  return { message, code };
}
