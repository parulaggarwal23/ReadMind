// DEV-08: tell the user up front when the server is not ready (missing API key, unwritable volume,
// vector store down), instead of letting every question fail. Also shows when the API is offline.
export default function HealthBanner({ health, offline, onRetry }) {
  if (offline) {
    return (
      <div className="health-banner bad" role="status" data-testid="health-banner">
        <strong>Can't reach the ReadMind server.</strong> It may be starting or restarting.
        <button type="button" className="chip" onClick={onRetry}>
          Retry now
        </button>
        <span className="muted small">Retrying automatically…</span>
      </div>
    );
  }
  if (!health || health.status === "ok" || !health.checks) return null;
  const failing = Object.entries(health.checks).filter(([, c]) => !c.ok && (c.required || !health.ready));
  const warnings = Object.entries(health.checks).filter(([, c]) => !c.ok && !c.required);
  const list = health.ready ? warnings : failing;
  if (!list.length) return null;
  return (
    <div className={`health-banner ${health.ready ? "warn" : "bad"}`} role="status" data-testid="health-banner">
      <strong>{health.ready ? "Running with warnings:" : "The server is not ready — questions will fail:"}</strong>
      <ul>
        {list.map(([name, c]) => (
          <li key={name}>
            <code>{name}</code> — {c.detail}
          </li>
        ))}
      </ul>
    </div>
  );
}
