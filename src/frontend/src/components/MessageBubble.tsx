import type { Citation, UiChatMessage } from "../types";
import { CitationChip } from "./CitationChip";

export interface MessageBubbleProps {
  message: UiChatMessage;
  onCitationSelect: (citation: Citation) => void;
}

function formatTokens(usage: NonNullable<UiChatMessage["usage"]>): string {
  const parts = [`${usage.total_tokens.toLocaleString()} tokens`];
  parts.push(`${usage.prompt_tokens.toLocaleString()} in`);
  parts.push(`${usage.completion_tokens.toLocaleString()} out`);
  return parts.join(" · ");
}

function formatLatency(latencyMs: number): string {
  return latencyMs >= 1000 ? `${(latencyMs / 1000).toFixed(1)} s` : `${Math.round(latencyMs)} ms`;
}

/** Assistant message footer: groundedness badge, usage and latency. */
function AnswerMeta({ message }: { message: UiChatMessage }) {
  const { verification, usage, latency_ms: latencyMs } = message;
  if (!verification && !usage && latencyMs === undefined) return null;
  return (
    <div className="answer-meta">
      {verification ? (
        <span
          className={`badge badge--${verification.passed ? "success" : "warning"}`}
          title="Groundedness: share of the answer supported by retrieved context"
        >
          {verification.passed ? "Grounded" : "Weakly grounded"} ·{" "}
          {Math.round(verification.score * 100)}%
        </span>
      ) : null}
      {usage ? <span className="answer-meta__item">{formatTokens(usage)}</span> : null}
      {latencyMs !== undefined ? (
        <span className="answer-meta__item">{formatLatency(latencyMs)}</span>
      ) : null}
    </div>
  );
}

/** Distinct notice shown when retrieval found no supporting context. */
function NoEvidenceNotice({ message }: { message: UiChatMessage }) {
  return (
    <div className="bubble bubble--assistant bubble--no-evidence" role="article">
      <div className="no-evidence">
        <span className="no-evidence__icon" aria-hidden="true">
          ⚠
        </span>
        <div className="no-evidence__body">
          <p className="no-evidence__title">No evidence found</p>
          <p className="no-evidence__text">
            The retriever found no passages matching this question, so the answer below is not
            grounded in your documents. Try rephrasing, or upload more relevant material.
          </p>
        </div>
      </div>
      {message.content.trim().length > 0 ? (
        <p className="bubble__text bubble__text--muted">{message.content}</p>
      ) : null}
      <AnswerMeta message={message} />
    </div>
  );
}

/**
 * A single chat message. Assistant bubbles render a citations row of chips
 * below the answer plus verification/usage metadata.
 */
export function MessageBubble({ message, onCitationSelect }: MessageBubbleProps) {
  if (message.role === "user") {
    return (
      <div className="message-row message-row--user">
        <div className="bubble bubble--user" role="article">
          <p className="bubble__text">{message.content}</p>
        </div>
      </div>
    );
  }

  if (message.context_found === false) {
    return (
      <div className="message-row message-row--assistant">
        <NoEvidenceNotice message={message} />
      </div>
    );
  }

  return (
    <div className="message-row message-row--assistant">
      <div className="bubble bubble--assistant" role="article">
        <p className="bubble__text">{message.content}</p>
        {message.citations.length > 0 ? (
          <div className="citations-row" aria-label="Sources cited in this answer">
            <span className="citations-row__label">Sources</span>
            {message.citations.map((citation, index) => (
              <CitationChip
                key={`${citation.chunk_id}-${index}`}
                index={index + 1}
                citation={citation}
                onSelect={onCitationSelect}
              />
            ))}
          </div>
        ) : null}
        <AnswerMeta message={message} />
      </div>
    </div>
  );
}
