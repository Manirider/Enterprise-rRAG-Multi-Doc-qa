export interface StatCardProps {
  label: string;
  value: number | string;
  /** Small secondary line under the value (e.g. a unit or hint). */
  hint?: string;
  /** Renders a skeleton instead of the value while loading. */
  loading?: boolean;
  tone?: "default" | "accent" | "success" | "warning";
}

/** Compact metric card used by the Admin dashboard. */
export function StatCard({ label, value, hint, loading = false, tone = "default" }: StatCardProps) {
  return (
    <div className={`stat-card stat-card--${tone}`}>
      <span className="stat-card__label">{label}</span>
      {loading ? (
        <span className="stat-card__value stat-card__value--skeleton" aria-hidden="true">
          &nbsp;
        </span>
      ) : (
        <span className="stat-card__value">
          {typeof value === "number" ? value.toLocaleString() : value}
        </span>
      )}
      {hint ? <span className="stat-card__hint">{hint}</span> : null}
    </div>
  );
}
