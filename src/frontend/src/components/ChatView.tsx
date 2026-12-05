import { useEffect, useRef, useState } from "react";
import type { Citation } from "../types";
import type { UseChatResult } from "../hooks/useChat";
import { ChatInput } from "./ChatInput";
import { MessageBubble } from "./MessageBubble";
import { SourcePreview } from "./SourcePreview";
import { CitationChip } from "./CitationChip";

const SUGGESTIONS = [
  "Summarize the key obligations in the contracts.",
  "What deadlines are mentioned across these documents?",
  "Compare the risk clauses in the uploaded files.",
];

interface SourceSelection {
  documentId: string;
  documentName: string;
  chunkId: string;
  pageNumber: number | null;
}

/**
 * Chat view: message log (role="log"), live streaming bubble with typing
 * cursor, no-evidence notice, citation chips, and the right-hand source
 * preview panel opened lazily from a citation.
 */
export function ChatView({ chat }: { chat: UseChatResult }) {
  const [source, setSource] = useState<SourceSelection | null>(null);
  const logEndRef = useRef<HTMLDivElement>(null);
  const shouldAutoScrollRef = useRef(true);

  const {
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
  } = chat;

  // Auto-scroll while the user stays near the bottom.
  useEffect(() => {
    if (!shouldAutoScrollRef.current) return;
    logEndRef.current?.scrollIntoView({ block: "end" });
  }, [messages, streamText]);

  const handleScroll = (event: React.UIEvent<HTMLDivElement>) => {
    const el = event.currentTarget;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    shouldAutoScrollRef.current = distanceFromBottom < 120;
  };

  const openCitation = (citation: Citation) => {
    setSource({
      documentId: citation.document_id,
      documentName: citation.document_name,
      chunkId: citation.chunk_id,
      pageNumber: citation.page_number,
    });
  };

  const showEmptyState = !isStreaming && messages.length === 0 && !loadingHistory;

  return (
    <div className={`chat-layout${source ? " chat-layout--with-source" : ""}`}>
      <section className="chat-main" aria-label="Conversation">
        {error ? (
          <div className="inline-error inline-error--banner" role="alert">
            <p>{error}</p>
            <div className="inline-error__actions">
              <button type="button" className="btn btn--ghost btn--small" onClick={retry}>
                Retry
              </button>
              <button
                type="button"
                className="btn btn--ghost btn--small"
                onClick={dismissError}
                aria-label="Dismiss error"
              >
                Dismiss
              </button>
            </div>
          </div>
        ) : null}

        {historyError ? (
          <div className="inline-error inline-error--banner" role="alert">
            <p>Could not load history: {historyError}</p>
            <button type="button" className="btn btn--ghost btn--small" onClick={() => void reloadHistory()}>
              Retry
            </button>
          </div>
        ) : null}

        <div className="message-log" role="log" aria-live="polite" aria-relevant="additions" onScroll={handleScroll}>
          {loadingHistory ? (
            <div className="message-log__loading" aria-live="polite">
              <span className="sr-status">Loading conversation…</span>
              {[0, 1].map((index) => (
                <div key={index} className="skeleton skeleton--bubble" />
              ))}
            </div>
          ) : null}

          {showEmptyState ? (
            <div className="chat-empty">
              <div className="chat-empty__mark" aria-hidden="true">
                RAG
              </div>
              <h2 className="chat-empty__title">Ask anything about your documents</h2>
              <p className="chat-empty__text">
                Answers cite the exact passages they come from, so you can verify every claim.
              </p>
              <div className="chat-empty__suggestions">
                {SUGGESTIONS.map((suggestion) => (
                  <button
                    key={suggestion}
                    type="button"
                    className="suggestion-chip"
                    onClick={() => void send(suggestion)}
                    disabled={isStreaming}
                  >
                    {suggestion}
                  </button>
                ))}
              </div>
            </div>
          ) : null}

          {messages.map((message) => (
            <MessageBubble key={message.id} message={message} onCitationSelect={openCitation} />
          ))}

          {isStreaming ? (
            <div className="message-row message-row--assistant">
              <div className="bubble bubble--assistant" role="article" aria-label="Assistant is answering">
                {streamText.length > 0 ? (
                  <>
                    <p className="bubble__text">
                      {streamText}
                      <span className="typing-cursor" aria-hidden="true" />
                    </p>
                    {streamCitations.length > 0 ? (
                      <div className="citations-row" aria-label="Sources cited in this answer">
                        <span className="citations-row__label">Sources</span>
                        {streamCitations.map((citation, index) => (
                          <CitationChip
                            key={`${citation.chunk_id}-${index}`}
                            index={index + 1}
                            citation={citation}
                            onSelect={openCitation}
                          />
                        ))}
                      </div>
                    ) : null}
                  </>
                ) : (
                  <div className="streaming-placeholder" aria-hidden="true">
                    <span className="streaming-placeholder__dot" />
                    <span className="streaming-placeholder__dot" />
                    <span className="streaming-placeholder__dot" />
                    <span className="streaming-placeholder__label">
                      {streamMeta && !streamMeta.context_found
                        ? "No matching context — composing reply…"
                        : "Retrieving and composing…"}
                    </span>
                  </div>
                )}
              </div>
            </div>
          ) : null}

          <div ref={logEndRef} />
        </div>

        <ChatInput onSend={(text) => void send(text)} disabled={isStreaming} />
      </section>

      {source ? (
        <SourcePreview
          documentId={source.documentId}
          documentName={source.documentName}
          highlightChunkId={source.chunkId}
          pageNumber={source.pageNumber}
          onClose={() => setSource(null)}
        />
      ) : null}
    </div>
  );
}
