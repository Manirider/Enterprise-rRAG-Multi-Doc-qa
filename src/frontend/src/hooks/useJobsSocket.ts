import { useCallback, useEffect, useRef, useState } from "react";
import { WS_BASE, api } from "../api/client";
import type { JobInfo, JobSocketMessage, JobStatus } from "../types";

export interface JobState {
  jobId: string;
  status: JobStatus;
  processed: number;
  total: number;
  error?: string;
  updatedAt: number;
}

export interface UseJobsSocketResult {
  /** Active (pending/running) job tracked for the global progress banner. */
  activeJob: JobState | null;
  /** Connection state of the /ws/jobs WebSocket. */
  connection: "connecting" | "open" | "closed";
  /** Starts tracking a job: WebSocket updates + REST polling fallback. */
  track: (jobId: string) => void;
  /** Clears the active job banner. */
  dismiss: () => void;
}

const POLL_INTERVAL_MS = 2_500;

function isJobSocketMessage(value: unknown): value is JobSocketMessage {
  if (typeof value !== "object" || value === null) return false;
  const record = value as Record<string, unknown>;
  const validType =
    record.type === "job.progress" || record.type === "job.completed" || record.type === "job.failed";
  return validType && typeof record.job_id === "string";
}

function isTerminal(status: JobStatus): boolean {
  return status === "completed" || status === "failed";
}

/**
 * Tracks background ingestion jobs.
 *
 * Connects to the `/ws/jobs` WebSocket for live progress and, as a fallback
 * (e.g. the socket is unavailable), polls `GET /api/jobs/{id}` while a job is
 * active. Exposes a single `activeJob` for the global progress banner.
 */
export function useJobsSocket(): UseJobsSocketResult {
  const [job, setJob] = useState<JobState | null>(null);
  const [connection, setConnection] = useState<"connecting" | "open" | "closed">("closed");
  const jobRef = useRef<JobState | null>(null);
  const pollTimerRef = useRef<number | null>(null);

  const stopPolling = useCallback(() => {
    if (pollTimerRef.current !== null) {
      window.clearInterval(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  }, []);

  const applyJob = useCallback((next: JobState) => {
    // Ignore stale updates for a job the user already dismissed.
    if (jobRef.current === null || jobRef.current.jobId !== next.jobId) return;
    jobRef.current = next;
    setJob(next);
    if (isTerminal(next.status)) stopPolling();
  }, [stopPolling]);

  const track = useCallback(
    (jobId: string) => {
      const initial: JobState = {
        jobId,
        status: "pending",
        processed: 0,
        total: 0,
        updatedAt: Date.now(),
      };
      jobRef.current = initial;
      setJob(initial);
      stopPolling();
      // REST polling fallback; socket messages take precedence when they arrive.
      pollTimerRef.current = window.setInterval(async () => {
        const current = jobRef.current;
        if (current === null || current.jobId !== jobId || isTerminal(current.status)) {
          stopPolling();
          return;
        }
        try {
          const info: JobInfo = await api.getJob(jobId);
          applyJob({
            jobId,
            status: info.status,
            processed: info.processed,
            total: info.total,
            error: info.error,
            updatedAt: Date.now(),
          });
        } catch {
          // transient poll failure — the next tick or the socket will retry
        }
      }, POLL_INTERVAL_MS);
    },
    [applyJob, stopPolling],
  );

  const dismiss = useCallback(() => {
    stopPolling();
    jobRef.current = null;
    setJob(null);
  }, [stopPolling]);

  // WebSocket lifecycle (single connection, no auto-reconnect: the REST
  // polling fallback covers progress while the socket is down).
  useEffect(() => {
    let socket: WebSocket | null = null;
    let disposed = false;

    const connect = () => {
      if (disposed) return;
      setConnection("connecting");
      try {
        socket = new WebSocket(WS_BASE);
      } catch {
        setConnection("closed");
        return;
      }
      socket.onopen = () => {
        if (!disposed) setConnection("open");
      };
      socket.onmessage = (event: MessageEvent<string>) => {
        if (disposed) return;
        let parsed: unknown;
        try {
          parsed = JSON.parse(event.data) as unknown;
        } catch {
          return;
        }
        if (!isJobSocketMessage(parsed)) return;
        const current = jobRef.current;
        if (current === null || current.jobId !== parsed.job_id) return;
        applyJob({
          jobId: parsed.job_id,
          status:
            parsed.type === "job.completed"
              ? "completed"
              : parsed.type === "job.failed"
                ? "failed"
                : "running",
          processed: parsed.processed ?? current.processed,
          total: parsed.total ?? current.total,
          error: parsed.error,
          updatedAt: Date.now(),
        });
      };
      socket.onclose = () => {
        if (!disposed) setConnection("closed");
      };
      socket.onerror = () => {
        // onclose follows and handles the state transition
      };
    };

    connect();
    return () => {
      disposed = true;
      stopPolling();
      if (socket !== null) {
        socket.onclose = null;
        socket.close();
      }
    };
  }, [applyJob, stopPolling]);

  return { activeJob: job, connection, track, dismiss };
}
