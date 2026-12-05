import { useState } from "react";
import { AdminView } from "./components/AdminView";
import { ChatView } from "./components/ChatView";
import { DocumentsView } from "./components/DocumentsView";
import { Sidebar } from "./components/Sidebar";
import { TopNav } from "./components/TopNav";
import { useChat } from "./hooks/useChat";
import { useHealth } from "./hooks/useHealth";
import { useJobsSocket } from "./hooks/useJobsSocket";
import { useSessions } from "./hooks/useSessions";
import type { MainView } from "./types";

/**
 * Application shell: left sidebar (sessions), top navigation between the
 * three views, a global "backend unreachable" banner and the global
 * background-job progress banner.
 */
export default function App() {
  const [view, setView] = useState<MainView>("chat");
  const [sidebarOpen, setSidebarOpen] = useState(false);

  const sessions = useSessions();
  const chat = useChat(sessions);
  const jobs = useJobsSocket();
  const health = useHealth(15_000);

  const apiOnline = health.error === null && health.health !== null;
  const backendDown = health.error !== null && health.health === null;

  const startNewChat = () => {
    sessions.clear();
    setView("chat");
    setSidebarOpen(false);
  };

  return (
    <div className="app-shell">
      <Sidebar
        sessions={sessions.sessions}
        activeId={sessions.activeId}
        loading={sessions.loading}
        error={sessions.error}
        open={sidebarOpen}
        onSelect={(id) => {
          sessions.select(id);
          setView("chat");
        }}
        onCreate={startNewChat}
        onDelete={sessions.remove}
        onClose={() => setSidebarOpen(false)}
        onRetry={() => void sessions.reload()}
      />

      <div className="app-main">
        <TopNav
          view={view}
          onViewChange={setView}
          onToggleSidebar={() => setSidebarOpen((prev) => !prev)}
          sidebarOpen={sidebarOpen}
          apiOnline={health.health !== null || health.error !== null ? apiOnline : null}
        />

        {backendDown ? (
          <div className="global-banner global-banner--error" role="alert">
            <span>
              {health.error?.startsWith("Cannot reach the API server")
                ? `${health.error} Data shown may be stale.`
                : `Cannot reach the API server (${health.error}). Data shown may be stale.`}
            </span>
            <button type="button" className="btn btn--ghost btn--small" onClick={health.refresh}>
              Retry connection
            </button>
          </div>
        ) : null}

        {jobs.activeJob && jobs.activeJob.status !== "completed" ? (
          jobs.activeJob.status === "failed" ? (
            <div className="global-banner global-banner--error" role="alert">
              <span>Background ingestion failed: {jobs.activeJob.error ?? "unknown error"}</span>
              <button
                type="button"
                className="icon-button"
                onClick={jobs.dismiss}
                aria-label="Dismiss ingestion error"
              >
                ×
              </button>
            </div>
          ) : (
            <div className="global-banner global-banner--info" role="status">
              <span>
                Ingesting in background: {jobs.activeJob.processed}
                {jobs.activeJob.total > 0 ? ` / ${jobs.activeJob.total}` : ""} file(s)
                {jobs.connection === "open" ? " · live" : " · polling"}
              </span>
              <div
                className={`progress progress--compact${jobs.activeJob.total === 0 ? " progress--indeterminate" : ""}`}
                role="progressbar"
                aria-label="Background ingestion progress"
                aria-valuemin={0}
                aria-valuemax={jobs.activeJob.total > 0 ? jobs.activeJob.total : undefined}
                aria-valuenow={jobs.activeJob.total > 0 ? jobs.activeJob.processed : undefined}
              >
                <div
                  className="progress__bar"
                  style={
                    jobs.activeJob.total > 0
                      ? { width: `${Math.round((jobs.activeJob.processed / jobs.activeJob.total) * 100)}%` }
                      : undefined
                  }
                />
              </div>
              <button
                type="button"
                className="icon-button"
                onClick={jobs.dismiss}
                aria-label="Dismiss ingestion progress"
              >
                ×
              </button>
            </div>
          )
        ) : null}

        <main className="view-host">
          {view === "chat" ? <ChatView chat={chat} /> : null}
          {view === "documents" ? (
            <DocumentsView onJobStarted={jobs.track} activeJob={jobs.activeJob} />
          ) : null}
          {view === "admin" ? (
            <AdminView
              health={health.health}
              healthError={health.error}
              onRefreshHealth={health.refresh}
            />
          ) : null}
        </main>
      </div>
    </div>
  );
}
