import { useCallback, useEffect, useRef, useState } from "react";
import { api, describeError } from "../api/client";
import type { HealthStatus } from "../types";

export interface HealthState {
  health: HealthStatus | null;
  loading: boolean;
  error: string | null;
  lastCheckedAt: number | null;
}

/**
 * Polls GET /api/health on an interval (default 15s) and exposes the last
 * result plus a manual `refresh`. Failures are surfaced as a message while
 * keeping the previous successful payload so the UI can degrade gracefully.
 */
export function useHealth(intervalMs = 15_000): HealthState & { refresh: () => void } {
  const [state, setState] = useState<HealthState>({
    health: null,
    loading: true,
    error: null,
    lastCheckedAt: null,
  });
  const inFlightRef = useRef(false);

  const refresh = useCallback(() => {
    if (inFlightRef.current) return;
    inFlightRef.current = true;
    setState((prev) => ({ ...prev, loading: prev.health === null }));
    api
      .getHealth()
      .then((health) => {
        setState({ health, loading: false, error: null, lastCheckedAt: Date.now() });
      })
      .catch((error: unknown) => {
        setState((prev) => ({
          ...prev,
          loading: false,
          error: describeError(error),
          lastCheckedAt: Date.now(),
        }));
      })
      .finally(() => {
        inFlightRef.current = false;
      });
  }, []);

  useEffect(() => {
    refresh();
    const timer = window.setInterval(refresh, intervalMs);
    return () => window.clearInterval(timer);
  }, [refresh, intervalMs]);

  return { ...state, refresh };
}
