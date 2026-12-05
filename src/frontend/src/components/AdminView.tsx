import { useCallback, useEffect, useRef, useState } from "react";
import { api, describeError } from "../api/client";
import type { AdminStats, HealthStatus } from "../types";
import { ConfirmModal } from "./Modal";
import { StatCard } from "./StatCard";
import { useToast } from "./Toast";

export interface AdminViewProps {
  health: HealthStatus | null;
  healthError: string | null;
  onRefreshHealth: () => void;
}

/* ------------------------------------------------------------------ */
/* Prometheus text exposition parsing                                   */
/* ------------------------------------------------------------------ */

export interface MetricSample {
  name: string;
  /** Label set rendered back as `{k="v", …}` (empty string when none). */
  labels: string;
  value: number;
}

const SAMPLE_PATTERN = /^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{.*\})?\s+(-?[0-9.eE+]+|NaN|[+-]?Inf)$/;

/**
 * Parses Prometheus plain-text exposition into samples. Lines that are
 * comments, empty or malformed are skipped. Non-finite values (NaN/±Inf)
 * are coerced to 0 so aggregations stay numeric; they are rare in the
 * metrics this dashboard shows.
 */
export function parseMetrics(text: string): MetricSample[] {
  const samples: MetricSample[] = [];
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (line.length === 0 || line.startsWith("#")) continue;
    const match = SAMPLE_PATTERN.exec(line);
    if (match === null) continue;
    const rawValue = match[3];
    const value = Number(rawValue);
    samples.push({
      name: match[1],
      labels: match[2] ?? "",
      value: Number.isFinite(value) ? value : 0,
    });
  }
  return samples;
}

interface MetricsSummary {
  httpRequestsTotal: number | null;
  avgLatencySeconds: number | null;
  llmTokensTotal: number | null;
  ingestionTotal: number | null;
  httpSeries: MetricSample[];
  latencySeries: MetricSample[];
  tokenSeries: MetricSample[];
  ingestionSeries: MetricSample[];
}

function sumByName(samples: MetricSample[], predicate: (name: string) => number | null): number | null {
  let total = 0;
  let matched = false;
  for (const sample of samples) {
    const weight = predicate(sample.name);
    if (weight === null) continue;
    total += sample.value * weight;
    matched = true;
  }
  return matched ? total : null;
}

/**
 * Derives the headline figures the admin dashboard must show:
 * HTTP request totals, average request latency (histogram sum/count),
 * LLM token totals and ingestion totals.
 */
export function summarizeMetrics(samples: MetricSample[]): MetricsSummary {
  const httpSeries = samples.filter(
    (sample) => sample.name.startsWith("http_") && sample.name.includes("request"),
  );
  const latencySum = samples.find(
    (sample) => sample.name.endsWith("_duration_seconds_sum") || sample.name.endsWith("_latency_seconds_sum"),
  );
  const latencyCount = samples.find(
    (sample) =>
      sample.name.endsWith("_duration_seconds_count") || sample.name.endsWith("_latency_seconds_count"),
  );
  const tokenSeries = samples.filter(
    (sample) => sample.name.includes("token") || sample.name.includes("llm"),
  );
  const ingestionSeries = samples.filter(
    (sample) =>
      sample.name.includes("ingest") ||
      sample.name.includes("document") ||
      sample.name.includes("chunk") ||
      sample.name.includes("upload"),
  );

  // `*_total` counters are summed; instantaneous gauges are summed as-is.
  const httpRequestsTotal = sumByName(httpSeries, (name) => (name.includes("total") ? 1 : null));
  const llmTokensTotal = sumByName(tokenSeries, (name) => (name.includes("total") ? 1 : null));
  const ingestionTotal = sumByName(ingestionSeries, (name) => (name.includes("total") ? 1 : null));

  return {
    httpRequestsTotal,
    avgLatencySeconds:
      latencySum && latencyCount && latencyCount.value > 0
        ? latencySum.value / latencyCount.value
        : null,
    llmTokensTotal,
    ingestionTotal,
    httpSeries,
    latencySeries: [latencySum, latencyCount].filter(
      (sample): sample is MetricSample => sample !== undefined,
    ),
    tokenSeries,
    ingestionSeries,
  };
}

function formatNumber(value: number | null, digits = 0): string {
  if (value === null) return "—";
  return value.toLocaleString(undefined, {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function formatUptime(seconds: number): string {
  const days = Math.floor(seconds / 86_400);
  const hours = Math.floor((seconds % 86_400) / 3_600);
  const minutes = Math.floor((seconds % 3_600) / 60);
  if (days > 0) return `${days}d ${hours}h`;
  if (hours > 0) return `${hours}h ${minutes}m`;
  return `${minutes}m ${Math.floor(seconds % 60)}s`;
}

/* ------------------------------------------------------------------ */
/* Component                                                            */
/* ------------------------------------------------------------------ */

const METRICS_POLL_MS = 15_000;

/** Admin dashboard: health strip, stats, live Prometheus metrics, danger zone. */
export function AdminView({ health, healthError, onRefreshHealth }: AdminViewProps) {
  const toast = useToast();
  const [stats, setStats] = useState<AdminStats | null>(null);
  const [statsLoading, setStatsLoading] = useState(true);
  const [statsError, setStatsError] = useState<string | null>(null);
  const [metricsText, setMetricsText] = useState<string>("");
  const [metricsError, setMetricsError] = useState<string | null>(null);
  const [metricsUpdatedAt, setMetricsUpdatedAt] = useState<number | null>(null);
  const [filter, setFilter] = useState("");
  const [confirmRecreate, setConfirmRecreate] = useState(false);
  const [recreating, setRecreating] = useState(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const loadStats = useCallback(async () => {
    setStatsLoading(true);
    try {
      const response = await api.getStats();
      if (!mountedRef.current) return;
      setStats(response);
      setStatsError(null);
    } catch (error) {
      if (!mountedRef.current) return;
      setStatsError(describeError(error));
    } finally {
      if (mountedRef.current) setStatsLoading(false);
    }
  }, []);

  const loadMetrics = useCallback(async () => {
    try {
      const text = await api.getMetrics();
      if (!mountedRef.current) return;
      setMetricsText(text);
      setMetricsError(null);
      setMetricsUpdatedAt(Date.now());
    } catch (error) {
      if (!mountedRef.current) return;
      setMetricsError(describeError(error));
    }
  }, []);

  useEffect(() => {
    void loadStats();
    void loadMetrics();
    const timer = window.setInterval(() => {
      void loadStats();
      void loadMetrics();
    }, METRICS_POLL_MS);
    return () => window.clearInterval(timer);
  }, [loadStats, loadMetrics]);

  const handleRecreate = async () => {
    setRecreating(true);
    try {
      const response = await api.recreateCollection();
      toast.push(
        response.recreated ? "Vector collection recreated." : "Collection reset acknowledged.",
        "success",
      );
      setConfirmRecreate(false);
      await Promise.all([loadStats(), loadMetrics()]);
    } catch (error) {
      toast.push(describeError(error), "error");
    } finally {
      setRecreating(false);
    }
  };

  const samples = parseMetrics(metricsText);
  const summary = summarizeMetrics(samples);
  const query = filter.trim().toLowerCase();
  const visibleSamples =
    query.length > 0
      ? samples.filter(
          (sample) => sample.name.toLowerCase().includes(query) || sample.labels.toLowerCase().includes(query),
        )
      : samples;

  const adminKeyConfigured = Boolean(import.meta.env.VITE_ADMIN_KEY);

  return (
    <div className="view admin-view">
      <div className="view__header">
        <div>
          <h1 className="view__title">Admin</h1>
          <p className="view__subtitle">System health, corpus statistics and observability</p>
        </div>
        <button
          type="button"
          className="btn btn--ghost"
          onClick={() => {
            onRefreshHealth();
            void loadStats();
            void loadMetrics();
          }}
          aria-label="Refresh all admin data"
        >
          ↻ Refresh all
        </button>
      </div>

      {/* Health strip (polled every 15s by the caller) */}
      <section className="panel health-strip" aria-label="Service health">
        <div className="health-strip__main">
          <span
            className={`health-dot health-dot--${
              health === null ? "unknown" : healthError !== null ? "bad" : health.status === "ok" ? "good" : "warn"
            }`}
            aria-hidden="true"
          />
          <div>
            <p className="health-strip__status">
              {health === null
                ? healthError !== null
                  ? "Backend unreachable"
                  : "Checking…"
                : `API ${health.status}`}
            </p>
            <p className="health-strip__meta">
              {health
                ? `v${health.version} · up ${formatUptime(health.uptime_seconds)}`
                : (healthError ?? "Waiting for first health check")}
            </p>
          </div>
        </div>
        {health ? (
          <div className="health-strip__checks">
            <span className={`check-chip ${health.checks.postgres ? "check-chip--ok" : "check-chip--bad"}`}>
              PostgreSQL {health.checks.postgres ? "✓" : "✗"}
            </span>
            <span className={`check-chip ${health.checks.qdrant ? "check-chip--ok" : "check-chip--bad"}`}>
              Qdrant {health.checks.qdrant ? "✓" : "✗"}
            </span>
          </div>
        ) : null}
        <button type="button" className="btn btn--ghost btn--small" onClick={onRefreshHealth}>
          Check now
        </button>
      </section>

      {/* Stats cards */}
      <section className="panel" aria-label="Corpus statistics">
        <div className="panel__header">
          <h2 className="panel__title">Statistics</h2>
          {!adminKeyConfigured ? (
            <span className="badge badge--warning" title="Set VITE_ADMIN_KEY to call /api/stats">
              VITE_ADMIN_KEY not set
            </span>
          ) : null}
        </div>
        {statsError && stats === null ? (
          <div className="inline-error" role="alert">
            <p>{statsError}</p>
            <button type="button" className="btn btn--ghost btn--small" onClick={() => void loadStats()}>
              Retry
            </button>
          </div>
        ) : (
          <div className="stat-grid">
            <StatCard label="Documents" value={stats?.documents ?? 0} loading={statsLoading} />
            <StatCard label="Chunks" value={stats?.chunks ?? 0} loading={statsLoading} />
            <StatCard label="Sessions" value={stats?.sessions ?? 0} loading={statsLoading} />
            <StatCard label="Messages" value={stats?.messages ?? 0} loading={statsLoading} />
            <StatCard
              label="Collections"
              value={stats?.collections ?? 0}
              loading={statsLoading}
              tone="accent"
            />
          </div>
        )}
        {statsError && stats !== null ? (
          <p className="panel__stale-note">Stats refresh failed: {statsError}</p>
        ) : null}
      </section>

      {/* Live metrics */}
      <section className="panel" aria-label="Prometheus metrics">
        <div className="panel__header">
          <h2 className="panel__title">Metrics</h2>
          <div className="panel__header-actions">
            <label className="visually-hidden" htmlFor="metrics-filter">
              Filter metrics
            </label>
            <input
              id="metrics-filter"
              type="search"
              className="input"
              placeholder="Filter metric name…"
              value={filter}
              onChange={(event) => setFilter(event.target.value)}
            />
            <button
              type="button"
              className="btn btn--ghost btn--small"
              onClick={() => void loadMetrics()}
              aria-label="Refresh metrics"
            >
              ↻
            </button>
          </div>
        </div>

        <div className="stat-grid stat-grid--metrics">
          <StatCard
            label="HTTP requests (total)"
            value={formatNumber(summary.httpRequestsTotal)}
            hint="sum of http_*request* counters"
            tone="success"
          />
          <StatCard
            label="Avg request latency"
            value={
              summary.avgLatencySeconds === null
                ? "—"
                : `${(summary.avgLatencySeconds * 1000).toFixed(1)} ms`
            }
            hint="histogram sum ÷ count"
          />
          <StatCard
            label="LLM tokens (total)"
            value={formatNumber(summary.llmTokensTotal)}
            hint="sum of token counters"
            tone="accent"
          />
          <StatCard
            label="Ingested (total)"
            value={formatNumber(summary.ingestionTotal)}
            hint="documents / chunks / uploads"
          />
        </div>

        {metricsError ? (
          <div className="inline-error" role="alert">
            <p>{metricsError}</p>
            <button type="button" className="btn btn--ghost btn--small" onClick={() => void loadMetrics()}>
              Retry
            </button>
          </div>
        ) : samples.length === 0 ? (
          <p className="empty-state__text">No metrics reported yet.</p>
        ) : (
          <div className="metrics-table-wrap">
            <table className="metrics-table">
              <caption className="visually-hidden">
                Parsed Prometheus samples
                {metricsUpdatedAt
                  ? `, last updated ${new Date(metricsUpdatedAt).toLocaleTimeString()}`
                  : ""}
              </caption>
              <thead>
                <tr>
                  <th scope="col">Metric</th>
                  <th scope="col">Labels</th>
                  <th scope="col" className="metrics-table__value">
                    Value
                  </th>
                </tr>
              </thead>
              <tbody>
                {visibleSamples.map((sample) => (
                  <tr key={`${sample.name}${sample.labels}`}>
                    <td className="metrics-table__name">{sample.name}</td>
                    <td className="metrics-table__labels">{sample.labels || "—"}</td>
                    <td className="metrics-table__value">
                      {sample.value.toLocaleString(undefined, { maximumFractionDigits: 4 })}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {visibleSamples.length === 0 ? (
              <p className="empty-state__text">No metrics match “{filter}”.</p>
            ) : null}
          </div>
        )}
        {metricsUpdatedAt ? (
          <p className="panel__stale-note">
            Auto-refreshes every {METRICS_POLL_MS / 1000}s · last updated{" "}
            {new Date(metricsUpdatedAt).toLocaleTimeString()}
          </p>
        ) : null}
      </section>

      {/* Danger zone */}
      <section className="panel panel--danger" aria-label="Danger zone">
        <div className="panel__header">
          <h2 className="panel__title">Danger zone</h2>
        </div>
        <div className="danger-row">
          <div>
            <p className="danger-row__title">Recreate vector collection</p>
            <p className="danger-row__text">
              Drops every indexed chunk and re-creates an empty collection. Documents stay listed
              but answers will have no context until re-ingested.
            </p>
          </div>
          <button
            type="button"
            className="btn btn--danger"
            onClick={() => setConfirmRecreate(true)}
            disabled={!adminKeyConfigured}
            title={adminKeyConfigured ? undefined : "Set VITE_ADMIN_KEY to enable this action"}
          >
            Recreate collection
          </button>
        </div>
      </section>

      <ConfirmModal
        open={confirmRecreate}
        title="Recreate vector collection"
        message="This will permanently delete all indexed vectors in the collection. The action cannot be undone. Continue?"
        confirmLabel="Recreate"
        busy={recreating}
        onConfirm={() => void handleRecreate()}
        onCancel={() => setConfirmRecreate(false)}
      />
    </div>
  );
}
