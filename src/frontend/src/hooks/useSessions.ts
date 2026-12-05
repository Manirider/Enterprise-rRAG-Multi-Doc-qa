import { useCallback, useEffect, useRef, useState } from "react";
import { api, describeError } from "../api/client";
import type { SessionMeta } from "../types";

const STORAGE_KEY = "enterprise-rag:session-id";

function readStoredSessionId(): string | null {
  try {
    return window.localStorage.getItem(STORAGE_KEY);
  } catch {
    return null; // storage unavailable (private mode / disabled cookies)
  }
}

function writeStoredSessionId(id: string | null): void {
  try {
    if (id === null) window.localStorage.removeItem(STORAGE_KEY);
    else window.localStorage.setItem(STORAGE_KEY, id);
  } catch {
    // non-fatal: session simply won't survive reloads
  }
}

export interface UseSessionsResult {
  sessions: SessionMeta[];
  activeId: string | null;
  loading: boolean;
  error: string | null;
  /** Selects a session and persists the choice in localStorage. */
  select: (id: string) => void;
  /** Deselects the active session (used when starting a brand-new chat). */
  clear: () => void;
  create: (title?: string) => Promise<SessionMeta>;
  remove: (id: string) => Promise<void>;
  reload: () => Promise<void>;
}

/**
 * Manages chat sessions: list, active selection (persisted to localStorage),
 * creation and deletion.
 */
export function useSessions(): UseSessionsResult {
  const [sessions, setSessions] = useState<SessionMeta[]>([]);
  const [activeId, setActiveId] = useState<string | null>(() => readStoredSessionId());
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const reload = useCallback(async () => {
    setLoading(true);
    try {
      const response = await api.getSessions();
      if (!mountedRef.current) return;
      setSessions(response.sessions);
      setError(null);
    } catch (err) {
      if (!mountedRef.current) return;
      setError(describeError(err));
    } finally {
      if (mountedRef.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  // Drop a restored session id if it no longer exists server-side.
  useEffect(() => {
    if (loading || activeId === null) return;
    if (sessions.length > 0 && !sessions.some((session) => session.id === activeId)) {
      setActiveId(null);
      writeStoredSessionId(null);
    }
  }, [sessions, activeId, loading]);

  const select = useCallback((id: string) => {
    setActiveId(id);
    writeStoredSessionId(id);
  }, []);

  const clear = useCallback(() => {
    setActiveId(null);
    writeStoredSessionId(null);
  }, []);

  const create = useCallback(async (title?: string): Promise<SessionMeta> => {
    const response = await api.createSession(title);
    const session = response.session;
    setSessions((prev) => [session, ...prev]);
    setActiveId(session.id);
    writeStoredSessionId(session.id);
    return session;
  }, []);

  const remove = useCallback(
    async (id: string) => {
      await api.deleteSession(id);
      setSessions((prev) => prev.filter((session) => session.id !== id));
      if (activeId === id) {
        setActiveId(null);
        writeStoredSessionId(null);
      }
    },
    [activeId],
  );

  return { sessions, activeId, loading, error, select, clear, create, remove, reload };
}
