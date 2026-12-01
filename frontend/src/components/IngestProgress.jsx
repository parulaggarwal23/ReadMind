import { useEffect, useState } from "react";
import { api } from "../api";
import ErrorNotice from "./ErrorNotice";

// DEV-02: ingestion runs as a background job; this card follows it (and survives page reloads).
export default function IngestProgress({ jobId, onDone, onDismiss }) {
  const [job, setJob] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let stop = false;
    let timer;
    const tick = async () => {
      try {
        const j = await api.ingestJob(jobId);
        if (stop) return;
        setJob(j);
        setError(null);
        if (j.status === "succeeded") {
          onDone?.(j);
          return;
        }
        if (j.status === "failed") return;
      } catch (e) {
        if (!stop) setError(e); // keep polling: the server may just be restarting
      }
      timer = setTimeout(tick, 2000);
    };
    tick();
    return () => {
      stop = true;
      clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jobId]);

  const pct = job?.progress ?? 0;
  const elapsed = job?.started_at ? Math.round((Date.now() / 1000 - job.started_at) / 60) : 0;
  return (
    <div className={`ingest-card ${job?.status || "queued"}`} data-testid="ingest-progress">
      <div className="ingest-head">
        <strong>
          {job?.status === "succeeded" ? "✅ " : job?.status === "failed" ? "❌ " : "⏳ "}
          Ingesting {job?.repo || "repository"}
        </strong>
        <span className="muted small">
          {job?.stage || "Queued"}
          {job?.status === "running" && elapsed > 0 ? ` · ${elapsed} min` : ""}
        </span>
        {(job?.status === "failed" || job?.status === "succeeded") && onDismiss && (
          <button type="button" className="chip" onClick={onDismiss}>
            Dismiss
          </button>
        )}
      </div>
      <div className="progress" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
        <div className="progress-bar" style={{ width: `${pct}%` }} />
      </div>
      {job?.status === "running" && (
        <p className="muted small">
          Large repositories take 10–30 minutes. You can keep using ReadMind or close this tab — the job keeps
          running on the server and this card comes back when you return.
        </p>
      )}
      {job?.status === "failed" && <ErrorNotice error={{ message: job.error, code: "INGESTION_FAILED" }} compact />}
      {error && <ErrorNotice error={error} compact />}
      {job?.log_tail?.length > 0 && (
        <details>
          <summary className="small">Log ({job.log_tail.length} lines)</summary>
          <pre className="log-tail">{job.log_tail.slice(-12).join("\n")}</pre>
        </details>
      )}
    </div>
  );
}
