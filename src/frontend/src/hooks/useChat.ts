import { useCallback, useEffect, useRef, useState } from "react";
import { api, describeError, isAbortError } from "../api/client";
import {
  asStreamCitations,
  asStreamDelta,
  asStreamDone,
  asStreamError,
  asStreamMeta,
} from "../api/sse";
import type {
  ChatRequestBody,
  Citation,
  StreamMeta,
  UiChatMessage,
} from "../types";
import type { UseSessionsResult } from "./useSessions";

const LOCAL_ID_PREFIX = "local-";

function makeLocalId(): string {
  return `${LOCAL_ID_PREFIX}${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

export interface UseChatResult {
  messages: UiChatMessage[];
  loadingHistory: boolean;
  historyError: string | null;
  isStreaming: boolean;
  /** Live answer text accumulated from `delta` events. */
  streamText: string;
  /** `meta` payload of the in-flight answer (retrieved sources, context flag). */
  streamMeta: StreamMeta | null;
  /** Citations received so far for the in-flight answer. */
  streamCitations: Citation[];
  /** Non-fatal error for the last send (network, backend `error` event…). */
  error: string | null;
  send: (query: string) => Promise<void>;
  /** Re-sends the last user query after a failure. */
  retry: () => void;
  dismissError: () => void;
  reloadHistory: () => Promise<void>;
}

/**
 * Chat orchestration: history loading for the active session, optimistic user
 * messages, SSE streaming of the answer, and assembly of the final assistant
 * message (citations, verification, usage, latency).
 *
 * Sessions are created on demand on the first message of a new chat.
 */
export function useChat(sessions: UseSessionsResult): UseChatResult {
  const [messages, setMessages] = useState<UiChatMessage[]>([]);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [isStreaming, setIsStreaming] = useState(false);
  const [streamText, setStreamText] = useState("");
  const [streamMeta, setStreamMeta] = useState<StreamMeta | null>(null);
  const [streamCitations, setStreamCitations] = useState<Citation[]>([]);
  const [error, setError] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const loadedSessionRef = useRef<string | null>(null);
  const lastQueryRef = useRef<string>("");
  const streamBufferRef = useRef("");
  const streamMetaRef = useRef<StreamMeta | null>(null);
  const streamCitationsRef = useRef<Citation[]>([]);
  const doneRef = useRef(false);
  const streamFailedRef = useRef(false);

  const { activeId, create } = sessions;

  const resetStreamState = useCallback(() => {
    streamBufferRef.current = "";
    streamMetaRef.current = null;
    streamCitationsRef.current = [];
    doneRef.current = false;
    streamFailedRef.current = false;
    setIsStreaming(false);
    setStreamText("");
    setStreamMeta(null);
    setStreamCitations([]);
  }, []);

  const loadHistory = useCallback(async (sessionId: string) => {
    setLoadingHistory(true);
    setHistoryError(null);
    try {
      const response = await api.getMessages(sessionId);
      if (loadedSessionRef.current !== sessionId) return; // stale response
      // Merge rather than replace: an optimistic local message (created while
      // this fetch was in flight) must not be clobbered by an empty history.
      setMessages((prev) => {
        const localOnly = prev.filter(
          (message) =>
            message.id.startsWith(LOCAL_ID_PREFIX) &&
            !response.messages.some((restored) => restored.id === message.id),
        );
        return [...response.messages, ...localOnly];
      });
      setHistoryError(null);
    } catch (err) {
      if (loadedSessionRef.current !== sessionId || isAbortError(err)) return;
      setHistoryError(describeError(err));
    } finally {
      if (loadedSessionRef.current === sessionId) setLoadingHistory(false);
    }
  }, []);

  // Switch sessions: abort any in-flight stream and load the new history.
  // The guard runs first so a stream started for a session that was created
  // moments ago (still settling as `activeId`) is never aborted by this effect.
  useEffect(() => {
    if (activeId === loadedSessionRef.current) return;

    abortRef.current?.abort();
    abortRef.current = null;
    resetStreamState();
    setError(null);

    if (activeId === null) {
      loadedSessionRef.current = null;
      setMessages([]);
      setLoadingHistory(false);
      setHistoryError(null);
      return;
    }

    loadedSessionRef.current = activeId;
    setMessages([]);
    void loadHistory(activeId);

    return () => {
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, [activeId, loadHistory, resetStreamState]);

  const reloadHistory = useCallback(async () => {
    const sessionId = activeId;
    if (sessionId === null) return;
    loadedSessionRef.current = sessionId;
    await loadHistory(sessionId);
  }, [activeId, loadHistory]);

  const send = useCallback(
    async (query: string) => {
      const trimmed = query.trim();
      if (trimmed.length === 0 || isStreaming) return;
      lastQueryRef.current = trimmed;
      setError(null);

      let controller: AbortController | null = null;
      try {
        // Auto-create + select a session on the first message of a new chat.
        let sessionId = activeId;
        if (sessionId === null) {
          const title = trimmed.length > 60 ? `${trimmed.slice(0, 57)}…` : trimmed;
          const session = await create(title);
          sessionId = session.id;
          // The new session's history is empty; adopt it without a fetch so the
          // optimistic user message below is not clobbered by a load.
          loadedSessionRef.current = sessionId;
          setMessages([]);
          setHistoryError(null);
        }

        const userMessage: UiChatMessage = {
          id: makeLocalId(),
          role: "user",
          content: trimmed,
          created_at: new Date().toISOString(),
          citations: [],
        };
        setMessages((prev) => [...prev, userMessage]);

        controller = new AbortController();
        abortRef.current = controller;
        streamBufferRef.current = "";
        streamMetaRef.current = null;
        streamCitationsRef.current = [];
        doneRef.current = false;
        streamFailedRef.current = false;
        setIsStreaming(true);
        setStreamText("");
        setStreamMeta(null);
        setStreamCitations([]);

        const body: ChatRequestBody = { query: trimmed, session_id: sessionId };

        await api.streamChat(
          body,
          {
            onMeta: (payload) => {
              const meta = asStreamMeta(payload);
              if (meta === null) return;
              streamMetaRef.current = meta;
              setStreamMeta(meta);
            },
            onDelta: (payload) => {
              const delta = asStreamDelta(payload);
              if (delta === null) return;
              streamBufferRef.current += delta.text;
              setStreamText(streamBufferRef.current);
            },
            onCitations: (payload) => {
              const citations = asStreamCitations(payload);
              if (citations === null) return;
              streamCitationsRef.current = citations.citations;
              setStreamCitations(citations.citations);
            },
            onDone: (payload) => {
              const done = asStreamDone(payload);
              if (done === null) return;
              doneRef.current = true;
              const meta = streamMetaRef.current;
              const assistant: UiChatMessage = {
                id: makeLocalId(),
                role: "assistant",
                content: streamBufferRef.current,
                created_at: new Date().toISOString(),
                citations: streamCitationsRef.current,
                context_found: meta?.context_found ?? true,
                retrieved: meta?.retrieved,
                verification: done.verification,
                usage: done.usage,
                latency_ms: done.latency_ms,
              };
              setMessages((prev) => [...prev, assistant]);
            },
            onError: (payload) => {
              const streamError = asStreamError(payload);
              streamFailedRef.current = true;
              setError(
                streamError !== null
                  ? `${streamError.message} (${streamError.code})`
                  : "The stream failed.",
              );
            },
          },
          controller.signal,
        );

        // The stream resolved without a `done` frame: connection dropped.
        if (!doneRef.current && !streamFailedRef.current && !controller.signal.aborted) {
          setError("The connection closed before the answer completed. Please retry.");
        }
      } catch (err) {
        if (isAbortError(err)) return; // session switched / unmounted
        setError(describeError(err));
      } finally {
        // Only tear down if this send still owns the stream: a session switch
        // (or a newer send) may have replaced or cleared the controller, and
        // must not be clobbered by this late finally.
        if (controller !== null && abortRef.current === controller) {
          abortRef.current = null;
          setIsStreaming(false);
          setStreamText("");
          setStreamMeta(null);
          setStreamCitations([]);
          streamBufferRef.current = "";
        }
      }
    },
    [activeId, create, isStreaming],
  );

  const retry = useCallback(() => {
    if (lastQueryRef.current.length === 0 || isStreaming) return;
    void send(lastQueryRef.current);
  }, [isStreaming, send]);

  const dismissError = useCallback(() => setError(null), []);

  // Release the stream controller on unmount.
  useEffect(() => {
    return () => {
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, []);

  return {
    messages,
    loadingHistory,
    historyError,
    isStreaming,
    streamText,
    streamMeta,
    streamCitations,
    error,
    send,
    retry,
    dismissError,
    reloadHistory,
  };
}
