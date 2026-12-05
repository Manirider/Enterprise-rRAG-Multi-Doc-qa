import type { Citation } from "../types";

export interface CitationChipProps {
  /** 1-based marker index shown as [n]. */
  index: number;
  citation: Citation;
  onSelect: (citation: Citation) => void;
}

function formatScore(score: number): string {
  return `${Math.round(score * 100)}%`;
}

function pageLabel(citation: Citation): string {
  return citation.page_number !== null ? `page ${citation.page_number}` : "no page number";
}

/**
 * Inline citation marker. Renders as a real <button> so it is keyboard
 * focusable and activatable with Enter/Space; opens the source preview.
 */
export function CitationChip({ index, citation, onSelect }: CitationChipProps) {
  const page = citation.page_number !== null ? `p. ${citation.page_number}` : "—";
  const label = `Open source ${index}: ${citation.document_name}, ${pageLabel(citation)}, relevance ${formatScore(citation.score)}`;
  return (
    <button
      type="button"
      className="citation-chip"
      onClick={() => onSelect(citation)}
      aria-label={label}
      title={`${citation.document_name} · ${pageLabel(citation)} · ${formatScore(citation.score)} relevance`}
    >
      <sup className="citation-chip__marker" aria-hidden="true">
        [{index}]
      </sup>
      <span className="citation-chip__doc">{citation.document_name}</span>
      <span className="citation-chip__page">{page}</span>
      <span className="citation-chip__score">{formatScore(citation.score)}</span>
    </button>
  );
}
