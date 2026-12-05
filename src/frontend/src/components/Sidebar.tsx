import { useState } from "react";
import type { SessionMeta } from "../types";
import { ConfirmModal } from "./Modal";
import { useToast } from "./Toast";

export interface SidebarProps {
  sessions: SessionMeta[];
  activeId: string | null;
  loading: boolean;
  error: string | null;
  open: boolean;
  onSelect: (id: string) => void;
  onCreate: () => void;
  onDelete: (id: string) => Promise<void>;
  onClose: () => void;
  onRetry: () => void;
}

function formatRelativeTime(iso: string): string {
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return "";
  const seconds = Math.round((Date.now() - then) / 1000);
  if (seconds < 60) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.round(hours / 24);
  if (days < 7) return `${days}d ago`;
  return new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

/**
 * Left sidebar: conversation list with create / select / delete actions.
 * On narrow viewports it slides over the content (controlled by `open`).
 */
export function Sidebar({
  sessions,
  activeId,
  loading,
  error,
  open,
  onSelect,
  onCreate,
  onDelete,
  onClose,
  onRetry,
}: SidebarProps) {
  const [pendingDelete, setPendingDelete] = useState<SessionMeta | null>(null);
  const [deleting, setDeleting] = useState(false);
  const toast = useToast();

  const confirmDelete = async () => {
    if (pendingDelete === null) return;
    setDeleting(true);
    try {
      await onDelete(pendingDelete.id);
      setPendingDelete(null);
    } catch (error) {
      toast.push(error instanceof Error ? error.message : "Could not delete the session.", "error");
    } finally {
      setDeleting(false);
    }
  };

  return (
    <>
      <div
        className={`sidebar-backdrop${open ? " sidebar-backdrop--visible" : ""}`}
        onClick={onClose}
        aria-hidden="true"
      />
      <nav className={`sidebar${open ? " sidebar--open" : ""}`} aria-label="Chat sessions">
        <div className="sidebar__header">
          <span className="sidebar__brand">
            <span className="sidebar__brand-mark" aria-hidden="true">
              R
            </span>
            <span className="sidebar__brand-text">DocuMind</span>
          </span>
          <button
            type="button"
            className="icon-button sidebar__close"
            onClick={onClose}
            aria-label="Close sidebar"
          >
            ×
          </button>
        </div>

        <button type="button" className="btn btn--primary sidebar__new" onClick={onCreate}>
          <span aria-hidden="true">＋</span> New chat
        </button>

        <div className="sidebar__section-label" id="sessions-label">
          Sessions
        </div>
        <ul className="session-list" aria-labelledby="sessions-label">
          {loading && sessions.length === 0 ? (
            [0, 1, 2].map((index) => (
              <li key={index} className="session-item session-item--skeleton" aria-hidden="true">
                <div className="skeleton skeleton--line" />
              </li>
            ))
          ) : error && sessions.length === 0 ? (
            <li className="session-list__state">
              <p className="session-list__error">{error}</p>
              <button type="button" className="btn btn--ghost btn--small" onClick={onRetry}>
                Retry
              </button>
            </li>
          ) : sessions.length === 0 ? (
            <li className="session-list__state">
              <p className="session-list__empty">No sessions yet. Start a new chat.</p>
            </li>
          ) : (
            sessions.map((session) => {
              const isActive = session.id === activeId;
              return (
                <li key={session.id}>
                  <div className={`session-item${isActive ? " session-item--active" : ""}`}>
                    <button
                      type="button"
                      className="session-item__select"
                      onClick={() => {
                        onSelect(session.id);
                        onClose();
                      }}
                      aria-current={isActive ? "true" : undefined}
                    >
                      <span className="session-item__title" title={session.title}>
                        {session.title}
                      </span>
                      <span className="session-item__meta">
                        {session.message_count} msg{session.message_count === 1 ? "" : "s"} ·{" "}
                        {formatRelativeTime(session.updated_at)}
                      </span>
                    </button>
                    <button
                      type="button"
                      className="icon-button session-item__delete"
                      onClick={() => setPendingDelete(session)}
                      aria-label={`Delete session "${session.title}"`}
                    >
                      ×
                    </button>
                  </div>
                </li>
              );
            })
          )}
        </ul>

        <footer className="sidebar__footer">Enterprise RAG · Multi-Document QA</footer>
      </nav>

      <ConfirmModal
        open={pendingDelete !== null}
        title="Delete session"
        message={
          pendingDelete
            ? `"${pendingDelete.title}" and its ${pendingDelete.message_count} message(s) will be permanently removed.`
            : ""
        }
        confirmLabel="Delete"
        busy={deleting}
        onConfirm={() => void confirmDelete()}
        onCancel={() => setPendingDelete(null)}
      />
    </>
  );
}
