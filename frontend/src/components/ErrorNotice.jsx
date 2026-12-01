// One readable error box for every failure (DEV-06, DEV-15): what happened, what to do, and a retry.
const TITLES = {
  LLM_QUOTA: "AI quota used up",
  LLM_UNAVAILABLE: "AI provider unavailable",
  LLM_TIMEOUT: "AI took too long",
  LLM_AUTH: "AI key problem on the server",
  LLM_NOT_CONFIGURED: "No AI provider configured",
  VECTOR_DB_UNAVAILABLE: "Search index unavailable",
  REPO_NOT_INDEXED: "Repository not indexed yet",
  GITHUB_RATE_LIMIT: "GitHub rate limit reached",
  BACKEND_UNAVAILABLE: "Server restarting",
  NETWORK: "Can't reach the server",
  CLIENT_TIMEOUT: "Request timed out",
  INGESTION_RUNNING: "Already ingesting",
  INVALID_REPO: "Invalid repository",
};

export default function ErrorNotice({ error, onRetry, compact = false }) {
  if (!error) return null;
  const e = typeof error === "string" ? { message: error } : error;
  const title = TITLES[e.code] || (e.status ? `Request failed (${e.status})` : "Something went wrong");
  return (
    <div className={`alert error error-notice ${compact ? "compact" : ""}`} role="alert" data-code={e.code || ""}>
      <div className="error-notice-head">
        <strong>{title}</strong>
        {e.code && <code className="error-code">{e.code}</code>}
      </div>
      <div>{e.message}</div>
      {e.hint && <div className="error-hint">{e.hint}</div>}
      {(e.retryAfter || onRetry) && (
        <div className="error-actions">
          {e.retryAfter ? <span className="muted small">Retry in about {e.retryAfter} s.</span> : null}
          {onRetry && (
            <button type="button" className="chip" onClick={onRetry}>
              Try again
            </button>
          )}
        </div>
      )}
    </div>
  );
}
