import { useEffect, useState } from "react";
import { api } from "../api";
import ErrorNotice from "./ErrorNotice";
import IngestProgress from "./IngestProgress";

const JOB_KEY = "readmind.ingestJob";

function normalise(input) {
  let t = input.trim();
  if (t.includes("github.com/")) {
    try {
      const u = new URL(t.startsWith("http") ? t : `https://${t}`);
      const parts = u.pathname.split("/").filter(Boolean);
      if (parts.length >= 2) t = `${parts[0]}/${parts[1]}`;
    } catch {
      t = t.split("github.com/")[1].split("/").slice(0, 2).join("/");
    }
  }
  return t.replace(/\.git$/, "");
}

// Verify a GitHub repository and start a background ingestion job (DEV-02 / DEV-03 / DEV-15).
export default function AddRepository({ onIngested, firstRun = false }) {
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [info, setInfo] = useState("");
  const [jobId, setJobId] = useState(() => {
    try {
      return localStorage.getItem(JOB_KEY);
    } catch {
      return null;
    }
  });

  const remember = (id) => {
    setJobId(id);
    try {
      if (id) localStorage.setItem(JOB_KEY, id);
      else localStorage.removeItem(JOB_KEY);
    } catch {
      /* storage unavailable */
    }
  };

  // pick up a job started from another tab / before a reload
  useEffect(() => {
    if (jobId) return;
    api
      .ingestJobs()
      .then((jobs) => {
        const running = jobs.find((j) => j.status === "running" || j.status === "queued");
        if (running) remember(running.id);
      })
      .catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function submit(e) {
    e?.preventDefault();
    const repo = normalise(input);
    setError(null);
    setInfo("");
    if (!repo) {
      setError({ message: "Enter a repository, e.g. facebook/react", code: "INVALID_REPO" });
      return;
    }
    setBusy(true);
    try {
      const v = await api.verifyRepo(repo);
      if (!v.valid) {
        setError({ message: v.error, code: v.code, retryAfter: v.retry_after });
        return;
      }
      if (v.ingesting_job) {
        remember(v.ingesting_job);
        setInfo(`${v.repo} is already being ingested — showing its progress.`);
        return;
      }
      if (v.already_indexed && !window.confirm(`${v.repo} is already in the Knowledge Base. Ingest it again to refresh it?`)) {
        return;
      }
      if (v.warning) setInfo(v.warning);
      const res = await api.ingest(v.repo);
      remember(res.job.id);
    } catch (err) {
      if (err.code === "INGESTION_RUNNING" && err.detail?.job) {
        remember(err.detail.job.id);
        setInfo(err.message);
      } else {
        setError(err);
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="glass-card add-repo" data-testid="add-repo">
      <h3>{firstRun ? "👋 Add your first repository" : "✨ Add Your Own Repository"}</h3>
      <p className="muted">
        {firstRun
          ? "The Knowledge Base is empty. Enter a public GitHub repository to download its code, commits, issues, PRs and reviews."
          : "Enter a public GitHub repository link to download its complete history into the Knowledge Base."}
      </p>
      <form className="add-repo-row" onSubmit={submit}>
        <input
          type="text"
          aria-label="GitHub repository"
          placeholder="e.g. parulaggarwal23/PolicyPal-AI"
          value={input}
          onChange={(e) => setInput(e.target.value)}
        />
        <button className="primary" disabled={busy}>
          {busy ? "Checking GitHub…" : "Verify & Add"}
        </button>
      </form>
      {info && <div className="alert">{info}</div>}
      <ErrorNotice error={error} compact />
      {jobId && (
        <IngestProgress
          jobId={jobId}
          onDone={(job) => onIngested?.(job)}
          onDismiss={() => remember(null)}
        />
      )}
    </div>
  );
}
