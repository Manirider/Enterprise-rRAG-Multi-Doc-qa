import type { MainView } from "../types";

export interface TopNavProps {
  view: MainView;
  onViewChange: (view: MainView) => void;
  onToggleSidebar: () => void;
  sidebarOpen: boolean;
  /** Health of the backend API for the status pill. */
  apiOnline: boolean | null;
}

const TABS: Array<{ view: MainView; label: string }> = [
  { view: "chat", label: "Chat" },
  { view: "documents", label: "Documents" },
  { view: "admin", label: "Admin" },
];

/** Top navigation: sidebar toggle, brand, primary tabs and API status pill. */
export function TopNav({ view, onViewChange, onToggleSidebar, sidebarOpen, apiOnline }: TopNavProps) {
  return (
    <header className="topnav">
      <button
        type="button"
        className="icon-button topnav__menu"
        onClick={onToggleSidebar}
        aria-label="Toggle sessions sidebar"
        aria-expanded={sidebarOpen}
      >
        ☰
      </button>

      <nav className="topnav__tabs" aria-label="Primary views">
        {TABS.map((tab) => (
          <button
            key={tab.view}
            type="button"
            className={`topnav__tab${view === tab.view ? " topnav__tab--active" : ""}`}
            onClick={() => onViewChange(tab.view)}
            aria-current={view === tab.view ? "page" : undefined}
          >
            {tab.label}
          </button>
        ))}
      </nav>

      <div
        className={`api-pill api-pill--${apiOnline === true ? "online" : apiOnline === false ? "offline" : "unknown"}`}
        title={
          apiOnline === true
            ? "Backend reachable"
            : apiOnline === false
              ? "Backend unreachable"
              : "Backend status unknown"
        }
      >
        <span className="api-pill__dot" aria-hidden="true" />
        <span className="api-pill__text">
          {apiOnline === true ? "API online" : apiOnline === false ? "API offline" : "API unknown"}
        </span>
      </div>
    </header>
  );
}
