import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api";
import ErrorNotice from "./ErrorNotice";

const VIEWS = [
  { id: "overview", label: "Overview" },
  { id: "security", label: "Security" },
  { id: "pipeline", label: "CI/CD pipeline" },
  { id: "deps", label: "Dependencies" },
  { id: "tests", label: "Test cases" },
  { id: "faults", label: "Fault Lab" },
];

const CATEGORY = {
  security: "Security",
  deployment: "Deployment",
  reliability: "Reliability",
  "config-release": "Config & release",
  "ci-dependencies": "CI & dependencies",
  "frontend-resilience": "Frontend resilience",
};

function Outcome({ value }) {
  if (!value) return <span className="oc oc-none">—</span>;
  const label = { passed: "pass", failed: "fail", skipped: "skip", flaky: "flaky" }[value] || value;
  return <span className={`oc oc-${value}`}>{label}</span>;
}

function Sev({ value }) {
  return <span className={`sev sev-${value}`}>{value}</span>;
}

function Tile({ label, value, sub, tone, onClick }) {
  return (
    <div
      className={`dv-tile ${tone || ""}`}
      onClick={onClick}
      role={onClick ? "button" : undefined}
      tabIndex={onClick ? 0 : undefined}
      style={onClick ? { cursor: "pointer" } : undefined}
      onKeyDown={onClick ? (e) => { if (e.key === "Enter" || e.key === " ") onClick(); } : undefined}
    >
      <div className="dv-tile-value">{value}</div>
      <div className="dv-tile-label">{label}</div>
      {sub && <div className="dv-tile-sub">{sub}</div>}
    </div>
  );
}

function fmtTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(d) ? iso : d.toLocaleString();
}

// ------------------------------------------------------------------ run-now control
function RunChecks({ onFinished }) {
  const [state, setState] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    api.devops.runStatus().then(setState).catch(() => {});
  }, []);

  useEffect(() => {
    if (!state?.running) return;
    const t = setInterval(async () => {
      try {
        const s = await api.devops.runStatus();
        setState(s);
        if (!s.running) onFinished?.();
      } catch (e) {
        setError(e);
      }
    }, 2000);
    return () => clearInterval(t);
  }, [state?.running, onFinished]);

  if (state && !state.allowed) {
    return <span className="muted small">Running checks from the UI is disabled on this server (CI runs them).</span>;
  }
  return (
    <span className="dv-run">
      <button
        type="button"
        className="primary"
        disabled={state?.running}
        onClick={async () => {
          setError(null);
          try {
            setState(await api.devops.run());
          } catch (e) {
            setError(e);
          }
        }}
      >
        {state?.running ? "Running pipeline…" : "▶ Run checks now"}
      </button>
      {state?.result && !state.running && (
        <span className="muted small">
          Last local run: <Outcome value={state.result.conclusion === "success" ? "passed" : "failed"} /> in{" "}
          {state.result.duration_s} s
        </span>
      )}
      <ErrorNotice error={error} compact />
    </span>
  );
}

// ------------------------------------------------------------------ selected repo card
function SelectedRepoCard({ repoHealth, onSanitized }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  if (!repoHealth) return null;
  const s = repoHealth.sanitization || {};
  const needsFix = s.status && s.status !== "CLEAN";

  async function handleSanitize() {
    setBusy(true);
    setErr(null);
    try {
      const res = await api.devops.sanitizeRepo(repoHealth.slug);
      onSanitized?.(res.repo_health);
    } catch (e) {
      setErr(e);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="card">
      <div className="dv-card-head">
        <div>
          <h3>Selected Repository: <span className="mono">{repoHealth.github}</span></h3>
          <p className="muted small">
            {repoHealth.total_docs.toLocaleString()} indexed docs · {repoHealth.graph_nodes.toLocaleString()} graph nodes ·{" "}
            {repoHealth.graph_edges.toLocaleString()} edges · indexed {fmtTime(repoHealth.indexed_at)}
          </p>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <span className={`oc ${s.status === "CLEAN" ? "oc-passed" : "oc-failed"}`}>
            Sanitization: {s.status || "—"}
          </span>
          {needsFix && (
            <button type="button" className="primary" disabled={busy} onClick={handleSanitize}>
              {busy ? "Sanitizing…" : "🧹 Sanitize Now"}
            </button>
          )}
        </div>
      </div>
      {err && <ErrorNotice error={err} compact />}
      <div className="dv-tiles" style={{ marginTop: 10 }}>
        <Tile label="Docs audited" value={s.docs_scanned ?? 0} sub="commits, PRs, issues, code" />
        <Tile label="Secrets unredacted" value={s.unredacted ?? 0} sub="in vector index" tone={s.unredacted ? "bad" : "good"} />
        <Tile label="Quarantined injections" value={s.quarantined ?? 0} sub="poisoned PR/issue prose" tone={s.quarantined ? "warn" : "good"} />
        <Tile
          label="Repo DevOps files"
          value={repoHealth.repo_devops_files?.length || 0}
          sub={repoHealth.repo_devops_files?.join(", ") || "none detected"}
        />
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ overview (100% repo-scoped)
function Overview({ repoHealth, go, onSanitized }) {
  const [showSecFiles, setShowSecFiles] = useState(false);
  const [secFilter, setSecFilter] = useState("blocking");
  const [openSecFile, setOpenSecFile] = useState(null);
  if (!repoHealth) return <div className="card skeleton tall" />;
  const gh = repoHealth.github_actions?.summary || {};
  const deps = repoHealth.dependencies || { counts: { error: 0, warning: 0 }, total_packages: 0 };
  const sec = repoHealth.security || { status: "PASSED", blocking_count: 0, warning_count: 0, files_scanned: 0, findings: [] };
  const san = repoHealth.sanitization || {};
  const secTone = sec.status === "BLOCKED" ? "bad" : sec.status === "PASSED" ? "good" : "";
  const visibleFindings = (secFilter === "blocking" && sec.blocking_count > 0)
    ? sec.findings.filter((f) => f.severity === "CRITICAL" || f.severity === "HIGH")
    : sec.findings;
  return (
    <div className="stack">
      <SelectedRepoCard repoHealth={repoHealth} onSanitized={onSanitized} />
      <div className="dv-tiles">
        <Tile
          label="Repo Security Scan"
          value={sec.status}
          sub={`${sec.blocking_count} blocking · ${sec.warning_count ?? 0} warnings · ${sec.files_scanned} files`}
          tone={secTone}
          onClick={() => { setShowSecFiles((v) => !v); setOpenSecFile(null); setSecFilter(sec.blocking_count > 0 ? "blocking" : "all"); }}
        />
        <Tile
          label="GitHub Actions"
          value={gh.success_rate != null ? `${gh.success_rate}%` : "—"}
          sub={gh.runs ? `${gh.passed || 0}/${gh.runs} recent runs passed` : (repoHealth.github_actions?.notice || "no recent runs")}
          tone={gh.last === "failure" ? "bad" : gh.success_rate === 100 ? "good" : ""}
          onClick={() => go?.("pipeline")}
        />
        <Tile
          label="CI Workflows"
          value={repoHealth.workflows?.length ?? 0}
          sub=".github/workflows/*.yml"
          onClick={() => go?.("pipeline")}
        />
        <Tile
          label="Dependency findings"
          value={`${deps.counts.error} / ${deps.counts.warning}`}
          sub={`errors / warnings · ${deps.total_packages} pkgs`}
          tone={deps.counts.error ? "bad" : ""}
          onClick={() => go?.("deps")}
        />
        <Tile
          label="KB Sanitization"
          value={san.status || "—"}
          sub={`${san.docs_scanned ?? 0} docs audited`}
          tone={san.unredacted ? "bad" : "good"}
          onClick={() => go?.("security")}
        />
      </div>

      {showSecFiles && (
        <div className="card">
          <div className="dv-card-head">
            <h3>Flagged files in <span className="mono">{repoHealth.github}</span> ({visibleFindings.length})</h3>
            <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
              {sec.blocking_count > 0 && sec.findings.length > sec.blocking_count && (
                <button
                  type="button"
                  className="chip"
                  onClick={() => { setSecFilter((f) => (f === "blocking" ? "all" : "blocking")); setOpenSecFile(null); }}
                >
                  {secFilter === "blocking" ? `Show all (${sec.findings.length})` : `Blocking only (${sec.blocking_count})`}
                </button>
              )}
              <button type="button" className="chip" onClick={() => setShowSecFiles(false)}>Close ✕</button>
            </div>
          </div>
          {visibleFindings.length ? (
            <div className="stack" style={{ marginTop: 8 }}>
              {visibleFindings.map((f, idx) => {
                const isOpen = openSecFile === idx;
                return (
                  <div key={idx} className="dv-finding">
                    <div className="dv-finding-head">
                      <Sev value={f.severity.toLowerCase()} />
                      <button
                        type="button"
                        className="chip mono"
                        onClick={() => setOpenSecFile(isOpen ? null : idx)}
                      >
                        📄 {f.location}{f.line ? `:${f.line}` : ""} {isOpen ? "▾" : "▸"}
                      </button>
                      <span className="small">{f.title}</span>
                    </div>
                    {isOpen && f.snippet?.length > 0 && (
                      <div className="dv-code-box">
                        <div className="muted small mono" style={{ marginBottom: 4 }}>
                          {f.location} — Line {f.line}
                        </div>
                        {f.snippet.map((s) => (
                          <div key={s.line} className={`dv-code-line ${s.match ? "match" : ""}`}>
                            <span className="dv-ln">{s.line}</span>
                            <code>{s.text || " "}</code>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          ) : (
            <p className="muted small">0 flagged files — all {sec.files_scanned} scanned files are clean.</p>
          )}
        </div>
      )}

      <div className="card">
        <div className="dv-card-head">
          <h3>Indexed Knowledge Breakdown · <span className="mono">{repoHealth.github}</span></h3>
          <span className="muted small">{repoHealth.total_docs.toLocaleString()} total documents</span>
        </div>
        <div className="dv-cat-row" style={{ marginTop: 8 }}>
          {Object.entries(repoHealth.counts || {}).map(([k, v]) => (
            <span key={k} className="chip">{k}: {v.toLocaleString()}</span>
          ))}
        </div>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ tests
function TestRow({ t }) {
  const [open, setOpen] = useState(false);
  const hasDetail = t.message || t.details || t.screenshots?.length || t.baseline_message || t.baseline_screenshots?.length;
  return (
    <li className={`dv-test ${t.outcome}`}>
      <button type="button" className="dv-test-row" onClick={() => hasDetail && setOpen(!open)} aria-expanded={open}>
        <span className={`suite suite-${t.kind}`}>{t.kind === "e2e" ? "browser" : t.kind}</span>
        <span className="dv-test-name">
          <span>{t.description || t.name}</span>
          <span className="muted small mono">{t.kind === "e2e" ? t.name : t.id}</span>
        </span>
        <span className="dv-before-after" title="before the fix → now">
          <Outcome value={t.baseline} /> <span className="muted">→</span> <Outcome value={t.outcome} />
        </span>
        <span className="muted small mono">{t.duration_s}s</span>
      </button>
      {open && (
        <div className="dv-test-detail">
          {(t.baseline_message || t.baseline_screenshots?.length > 0) && (
            <div className="dv-before">
              <h5>{t.baseline === "skipped" ? "Before the fix (not runnable)" : "Before the fix"}</h5>
              {t.baseline_message && <pre className="log-tail">{t.baseline_message}</pre>}
              {t.baseline_screenshots?.map((s) => (
                <a key={s} href={api.artifactUrl(s)} target="_blank" rel="noreferrer">
                  <img className="dv-shot" src={api.artifactUrl(s)} alt={`What the user saw before the fix: ${t.name}`} />
                </a>
              ))}
            </div>
          )}
          {t.message && (
            <>
              <h5>Now</h5>
              <pre className="log-tail">{t.message}</pre>
            </>
          )}
          {t.details && t.outcome === "failed" && (
            <details>
              <summary className="small">Full failure output</summary>
              <pre className="log-tail">{t.details}</pre>
            </details>
          )}
          {t.screenshots?.map((s) => (
            <a key={s} href={api.artifactUrl(s)} target="_blank" rel="noreferrer">
              <img className="dv-shot" src={api.artifactUrl(s)} alt={`Screenshot when "${t.name}" failed`} />
            </a>
          ))}
        </div>
      )}
    </li>
  );
}

function IssueCard({ issue, tests }) {
  const [open, setOpen] = useState(issue.status !== "fixed");
  return (
    <div className={`card dv-issue status-${issue.status}`} data-testid={`issue-${issue.id}`}>
      <button type="button" className="dv-issue-head" onClick={() => setOpen(!open)} aria-expanded={open}>
        <span className="mono dv-issue-id">{issue.id}</span>
        <span className="dv-issue-title">{issue.title}</span>
        <Sev value={issue.severity} />
        <span className="chip">{CATEGORY[issue.category] || issue.category}</span>
        <span className={`oc ${issue.status === "fixed" ? "oc-passed" : issue.status === "open" ? "oc-failed" : "oc-none"}`}>
          {issue.status}
        </span>
        <span className="muted small">
          {issue.test_count} tests{issue.baseline_available ? ` · ${issue.failed_before} failed before fix` : ""}
        </span>
      </button>
      {open && (
        <div className="dv-issue-body">
          <div className="dv-issue-grid">
            <div>
              <h5>What the user does</h5>
              <p>{issue.user_action}</p>
              <h5>What went wrong for them</h5>
              <p>{issue.symptom}</p>
            </div>
            <div>
              <h5>Root cause</h5>
              <p>{issue.root_cause}</p>
              <h5>Fix</h5>
              <p>{issue.fix}</p>
              <p className="muted small mono">{(issue.files || []).join(" · ")}</p>
            </div>
          </div>
          <ul className="dv-tests">
            {tests.map((t) => (
              <TestRow key={`${t.suite}:${t.id}`} t={t} />
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function Tests({ report, reload }) {
  const [suite, setSuite] = useState("all");
  const [status, setStatus] = useState("all");
  const [q, setQ] = useState("");
  const filter = (t) =>
    (suite === "all" || t.kind === suite) &&
    (status === "all" || t.outcome === status || (status === "fixed" && t.baseline === "failed" && t.outcome === "passed")) &&
    (!q || `${t.name} ${t.description} ${t.id}`.toLowerCase().includes(q.toLowerCase()));
  const byIssue = useMemo(() => {
    const m = {};
    for (const t of report.tests) for (const i of t.issues?.length ? t.issues : ["_other"]) (m[i] = m[i] || []).push(t);
    return m;
  }, [report.tests]);
  const suites = report.suites;
  return (
    <div className="stack">
      <div className="card dv-toolbar">
        <div className="segmented" role="radiogroup" aria-label="Suite">
          {[["all", "All"], ["api", "Backend API"], ["infra", "Infrastructure"], ["e2e", "Browser (user journeys)"]].map(([k, l]) => (
            <button key={k} type="button" role="radio" aria-checked={suite === k} className={suite === k ? "seg active" : "seg"} onClick={() => setSuite(k)}>
              {l}
            </button>
          ))}
        </div>
        <select value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Status">
          <option value="all">Any result</option>
          <option value="failed">Failing now</option>
          <option value="passed">Passing</option>
          <option value="fixed">Fixed (failed before)</option>
        </select>
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search test cases…" aria-label="Search tests" />
        <RunChecks onFinished={reload} />
      </div>
      <p className="muted small">
        {["backend", "e2e"].map((k) =>
          suites[k] ? (
            <span key={k}>
              {k === "e2e" ? "Browser" : "Backend"} suite: {fmtTime(suites[k].generated_at)}
              {suites[k].git_sha ? ` · ${suites[k].git_sha}` : ""} ·{" "}
            </span>
          ) : (
            <span key={k}>{k === "e2e" ? "Browser" : "Backend"} suite: not run yet · </span>
          ),
        )}
        "before" = the same test run against the code before the fixes
        {suites.backend_baseline ? ` (${suites.backend_baseline.git_sha})` : ""}.
      </p>
      {report.issues.map((issue) => {
        const tests = (byIssue[issue.id] || []).filter(filter);
        if (!tests.length && (q || status !== "all" || suite !== "all")) return null;
        return <IssueCard key={issue.id} issue={issue} tests={tests} />;
      })}
      {(byIssue._other || []).filter(filter).length > 0 && (
        <div className="card">
          <h3>Other automated checks</h3>
          <ul className="dv-tests">
            {byIssue._other.filter(filter).map((t) => (
              <TestRow key={`${t.suite}:${t.id}`} t={t} />
            ))}
          </ul>
        </div>
      )}
      <div className="card">
        <h3>AI-generated tests (Qodo Cover / CodiumAI)</h3>
        {report.ai_tests?.available ? (
          <table className="dv-table">
            <thead>
              <tr><th>Source</th><th>Test file</th><th>Coverage before</th><th>After</th><th>Target</th></tr>
            </thead>
            <tbody>
              {report.ai_tests.rows.map((r) => (
                <tr key={r.source}>
                  <td className="mono">{r.source}</td><td className="mono">{r.test_file}</td>
                  <td>{r.before}%</td><td>{r.after}%</td><td>{r.target}%</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p className="muted">{report.ai_tests?.message}</p>
        )}
      </div>
      {report.coverage && (
        <div className="card">
          <h3>Least-covered backend files ({report.coverage.line_pct}% overall)</h3>
          <table className="dv-table">
            <tbody>
              {report.coverage.files.slice(0, 10).map((f) => (
                <tr key={f.file}>
                  <td className="mono">{f.file}</td>
                  <td style={{ width: "50%" }}>
                    <div className="progress"><div className="progress-bar" style={{ width: `${f.pct}%` }} /></div>
                  </td>
                  <td>{f.pct}%</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ pipeline (selected repo CI/CD)
function Pipeline({ repoHealth, onRefresh }) {
  if (!repoHealth) return <div className="card skeleton tall" />;
  const gh = repoHealth.github_actions || {};
  const workflows = repoHealth.workflows || [];
  const runs = gh.runs || [];

  return (
    <div className="stack">
      <div className="card dv-toolbar">
        <strong>
          GitHub Actions · <span className="mono">{repoHealth.github}</span>
        </strong>
        <button type="button" className="chip" onClick={() => onRefresh?.(true)}>
          ↻ Refresh
        </button>
      </div>
      {gh.notice && <div className="alert">{gh.notice}</div>}

      <div className="card">
        <h3>Workflow definitions in repository ({workflows.length})</h3>
        {workflows.length ? (
          <table className="dv-table" style={{ marginTop: 8 }}>
            <thead>
              <tr><th>File</th><th>Workflow</th><th>Triggers</th><th>Jobs</th></tr>
            </thead>
            <tbody>
              {workflows.map((w) => (
                <tr key={w.file}>
                  <td className="mono small">{w.file}</td>
                  <td><strong>{w.name}</strong></td>
                  <td className="small muted">{w.triggers.join(", ") || "—"}</td>
                  <td className="mono small">{w.jobs.join(", ") || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p className="muted small">No <code>.github/workflows/*.yml</code> files found in this repository clone.</p>
        )}
      </div>

      {runs.map((run) => (
        <div key={run.id} className={`card dv-run-card ${run.conclusion || ""}`}>
          <div className="dv-card-head">
            <span>
              <Outcome value={run.conclusion === "success" ? "passed" : run.conclusion === "failure" ? "failed" : null} />{" "}
              <strong>{run.name}</strong>
            </span>
            <span className="muted small mono">
              {run.branch} · {run.sha} · {run.event} · {fmtTime(run.created_at)}
            </span>
          </div>
          {run.url && <a className="gh-link small" href={run.url} target="_blank" rel="noreferrer">Run on GitHub ↗</a>}
        </div>
      ))}
      {!runs.length && !gh.notice && (
        <div className="card muted small">No recent GitHub Actions runs returned for {repoHealth.github}.</div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ dependencies (selected repo)
function Deps({ repoHealth }) {
  if (!repoHealth) return <div className="card skeleton" />;
  const deps = repoHealth.dependencies || { manifests: [], total_packages: 0, counts: { error: 0, warning: 0 }, findings: [] };
  return (
    <div className="stack">
      <div className="dv-tiles">
        <Tile label="Repository" value={repoHealth.github.split("/")[1] || repoHealth.github} sub={repoHealth.github} />
        <Tile label="Manifests found" value={deps.manifests.length} sub={deps.manifests.slice(0, 3).join(", ") || "none"} />
        <Tile label="Packages declared" value={deps.total_packages} sub="requirements / package.json" />
        <Tile label="Errors" value={deps.counts.error} tone={deps.counts.error ? "bad" : "good"} />
        <Tile label="Warnings" value={deps.counts.warning} />
      </div>
      <div className="card">
        <h3>Dependency &amp; Lockfile Findings for <span className="mono">{repoHealth.github}</span></h3>
        <table className="dv-table" style={{ marginTop: 8 }}>
          <thead>
            <tr><th>Level</th><th>Ecosystem</th><th>File</th><th>Finding</th><th>Fix</th></tr>
          </thead>
          <tbody>
            {deps.findings.map((f, i) => (
              <tr key={i}>
                <td><span className={`oc ${f.level === "error" ? "oc-failed" : "oc-flaky"}`}>{f.level}</span></td>
                <td className="mono small">{f.ecosystem}</td>
                <td className="mono small">{f.file}</td>
                <td><strong>{f.title}</strong></td>
                <td className="small">{f.fix}</td>
              </tr>
            ))}
            {!deps.findings.length && (
              <tr><td colSpan={5} className="muted">No dependency or lockfile issues detected in {repoHealth.github}.</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ fault lab
function Faults() {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const load = () => api.devops.faults().then(setData).catch(setError);
  useEffect(() => {
    load();
  }, []);
  if (error) return <ErrorNotice error={error} />;
  if (!data) return <div className="card skeleton" />;
  return (
    <div className="stack">
      <div className="card dv-toolbar">
        <p className="muted" style={{ flex: 1, margin: 0 }}>
          Make one dependency fail the way it fails in production, then use the Ask, Compare or Knowledge Base tabs
          to see what a user experiences. {data.enabled ? "" : "Disabled on this server (DEVOPS_FAULTS_ENABLED=false)."}
        </p>
        <button type="button" className="chip" onClick={() => api.devops.resetFaults().then(setData)}>
          Turn all off
        </button>
      </div>
      {data.faults.map((f) => (
        <div key={f.name} className={`card dv-fault ${f.enabled ? "on" : ""}`}>
          <label className="dv-switch">
            <input
              type="checkbox"
              checked={f.enabled}
              disabled={!data.enabled}
              onChange={(e) => {
                const on = e.target.checked;
                // optimistic: show the new state at once, then confirm with the server's state
                setData((d) => ({ ...d, faults: d.faults.map((x) => (x.name === f.name ? { ...x, enabled: on } : x)) }));
                api.devops.setFault(f.name, on).then(setData).catch(setError);
              }}
              aria-label={f.label}
            />
            <span>
              <strong>{f.label}</strong> <span className="muted small">· {f.dependency}</span>{" "}
              <span className="chip mono">{f.issue}</span>
            </span>
          </label>
          <div className="dv-issue-grid">
            <div>
              <h5>Before the fix the user saw</h5>
              <p>{f.user_sees_before}</p>
            </div>
            <div>
              <h5>Now the user sees</h5>
              <p>{f.user_sees_now}</p>
            </div>
          </div>
        </div>
      ))}
    </div>
  );
}

// ------------------------------------------------------------------ security pipeline (Stage 5 UI)
const STAGE_TONE = { PASSED: "passed", BLOCKED: "failed", WAIVED: "flaky" };

function SecurityPipeline({ repo, repoHealth, onUpdated }) {
  const [data, setData] = useState(null);
  const [selected, setSelected] = useState(1);
  const [openFile, setOpenFile] = useState(null);
  const [runState, setRunState] = useState(null);
  const [error, setError] = useState(null);

  const load = useCallback(() => {
    setError(null);
    api.devops.security().then(setData).catch(setError);
  }, []);

  useEffect(() => {
    load();
    api.devops.runSecurityStatus().then(setRunState).catch(() => {});
  }, [load]);

  useEffect(() => {
    if (!runState?.running) return;
    const t = setInterval(async () => {
      try {
        const s = await api.devops.runSecurityStatus();
        setRunState(s);
        if (!s.running) {
          load();
          onUpdated?.();
        }
      } catch (e) {
        setError(e);
      }
    }, 1500);
    return () => clearInterval(t);
  }, [runState?.running, load, onUpdated]);

  const stages = data?.stages || [];
  const activeStage = stages.find((s) => s.stage === selected) || stages[0];
  const totals = data?.totals || {};

  return (
    <div className="stack">
      {repoHealth && (
        <div className="card">
          <div className="dv-card-head">
            <div>
              <h3>Selected Repo Security: <span className="mono">{repoHealth.github}</span></h3>
              <p className="muted small">
                {repoHealth.security?.files_scanned ?? 0} source/config files scanned ·{" "}
                {repoHealth.sanitization?.docs_scanned ?? 0} indexed docs audited
              </p>
            </div>
            <span className={`oc ${repoHealth.security?.status === "PASSED" ? "oc-passed" : repoHealth.security?.status === "BLOCKED" ? "oc-failed" : "oc-flaky"}`}>
              {repoHealth.security?.status || "PASSED"}
            </span>
          </div>
          {repoHealth.security?.findings?.length > 0 ? (
            <div className="stack" style={{ marginTop: 10 }}>
              <p className="muted small">
                Flagged in <strong>{repoHealth.security.findings.length}</strong> file(s) — click a file name to inspect the exact line:
              </p>
              {repoHealth.security.findings.map((f, idx) => {
                const isOpen = openFile === idx;
                return (
                  <div key={idx} className="dv-finding">
                    <div className="dv-finding-head">
                      <Sev value={f.severity.toLowerCase()} />
                      <button
                        type="button"
                        className="chip mono"
                        onClick={() => setOpenFile(isOpen ? null : idx)}
                        title="Click to inspect exact line"
                      >
                        📄 {f.location}{f.line ? `:${f.line}` : ""} {isOpen ? "▾" : "▸"}
                      </button>
                      <strong>{f.title}</strong>
                      <span className="chip mono">{f.category}</span>
                    </div>
                    {isOpen && f.snippet?.length > 0 && (
                      <div className="dv-code-box">
                        <div className="muted small mono" style={{ marginBottom: 4 }}>
                          {f.location} — Line {f.line}
                        </div>
                        {f.snippet.map((s) => (
                          <div key={s.line} className={`dv-code-line ${s.match ? "match" : ""}`}>
                            <span className="dv-ln">{s.line}</span>
                            <code>{s.text || " "}</code>
                          </div>
                        ))}
                      </div>
                    )}
                    <div className="small"><strong>Fix:</strong> <code>{f.fix}</code></div>
                  </div>
                );
              })}
            </div>
          ) : (
            <p className="muted small" style={{ marginTop: 8 }}>
              No secrets, container issues, or unredacted credentials found in {repoHealth.github}.
            </p>
          )}
        </div>
      )}

      <div className="card dv-sec-head">
        <div>
          <h3>ReadMind CI/CD Vulnerability Pipeline</h3>
          <p className="muted small">
            4-stage security gate tailored to ReadMind: source secrets &amp; SAST → dependencies &amp; containers →
            knowledge-base sanitization &amp; AI security → SBOM &amp; release gate.
          </p>
        </div>
        <div className="dv-sec-actions">
          {data && (
            <span className={`oc oc-${STAGE_TONE[data.overall_status] || "none"}`}>
              Gate: {data.overall_status}
            </span>
          )}
          <button
            type="button"
            className="primary"
            disabled={runState?.running}
            onClick={async () => {
              setError(null);
              try {
                setRunState(await api.devops.runSecurity(true));
              } catch (e) {
                setError(e);
              }
            }}
          >
            {runState?.running ? "Scanning Stages 1–4…" : "▶ Run Security Pipeline"}
          </button>
        </div>
      </div>

      <ErrorNotice error={error} onRetry={load} />

      {data && (
        <>
          <div className="dv-tiles">
            <Tile
              label="Critical / High"
              value={`${(totals.critical || 0) + (totals.high || 0)}`}
              sub="blocking findings"
              tone={(totals.critical || 0) + (totals.high || 0) ? "bad" : "good"}
            />
            <Tile label="Medium / Moderate" value={totals.medium || 0} sub="warnings" tone={totals.medium ? "warn" : "good"} />
            <Tile label="Waived" value={totals.waived || 0} sub={data.policy_file} />
            <Tile label="Last scan" value={data.generated_at ? new Date(data.generated_at).toLocaleTimeString() : "—"} sub="local + CI policy" />
          </div>

          <div className="dv-stage-flow" role="tablist" aria-label="Security pipeline stages">
            {stages.map((st, idx) => (
              <div key={st.stage} className="dv-stage-wrap">
                <button
                  type="button"
                  role="tab"
                  aria-selected={selected === st.stage}
                  className={`card dv-stage-card ${selected === st.stage ? "active" : ""} ${
                    st.status === "BLOCKED" ? "bad" : st.status === "PASSED" ? "good" : "warn"
                  }`}
                  onClick={() => setSelected(st.stage)}
                >
                  <div className="dv-stage-top">
                    <span className="muted small">Stage {st.stage}</span>
                    <span className={`oc oc-${STAGE_TONE[st.status] || "none"}`}>{st.status}</span>
                  </div>
                  <strong>{st.name}</strong>
                  <div className="muted small">{st.summary}</div>
                </button>
                {idx < stages.length - 1 && <span className="dv-stage-arrow" aria-hidden="true">→</span>}
              </div>
            ))}
          </div>

          {activeStage && (
            <div className="card">
              <div className="dv-stage-detail-head">
                <h4>
                  Stage {activeStage.stage}: {activeStage.name}
                </h4>
                <span className={`oc oc-${STAGE_TONE[activeStage.status] || "none"}`}>{activeStage.status}</span>
              </div>
              <p className="muted small">{activeStage.summary}</p>
              {activeStage.sbom && (
                <p className="small mono">
                  SBOMs: {activeStage.sbom.path} ({activeStage.sbom.components} Python)
                  {activeStage.sbom.frontend_path && ` · ${activeStage.sbom.frontend_path} (${activeStage.sbom.frontend_components} npm)`}
                </p>
              )}
              {activeStage.audit?.per_repo?.length > 0 && (
                <div style={{ marginTop: 12 }}>
                  <h5>Live Platform Repositories Audited ({activeStage.audit.repos_audited})</h5>
                  <table className="dv-table" style={{ marginTop: 6 }}>
                    <thead>
                      <tr>
                        <th>GitHub Repository</th>
                        <th>Docs Scanned</th>
                        <th>Quarantined (Injection)</th>
                        <th>Unredacted Secrets</th>
                        <th>Status</th>
                      </tr>
                    </thead>
                    <tbody>
                      {activeStage.audit.per_repo.map((r) => (
                        <tr key={r.repo} style={r.slug === repo ? { background: "rgba(37, 99, 235, 0.08)" } : undefined}>
                          <td className="mono small">
                            {r.repo} {r.slug === repo && <span className="chip">selected</span>}
                          </td>
                          <td>{r.docs_scanned}</td>
                          <td>{r.quarantined}</td>
                          <td>{r.unredacted}</td>
                          <td><span className={`oc ${r.status === "CLEAN" ? "oc-passed" : "oc-failed"}`}>{r.status}</span></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {activeStage.findings?.length ? (
                <div className="stack" style={{ marginTop: 12 }}>
                  {activeStage.findings.map((f) => (
                    <div key={f.id} className="dv-finding">
                      <div className="dv-finding-head">
                        <Sev value={f.severity.toLowerCase()} />
                        <strong>{f.title}</strong>
                        <span className="chip mono">{f.category}</span>
                        {f.waived && <span className="oc oc-flaky">WAIVED</span>}
                      </div>
                      <div className="muted small mono">{f.location}</div>
                      <div className="small">{f.detail}</div>
                      <div className="small">
                        <strong>Fix:</strong> <code>{f.fix}</code>
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="muted small" style={{ marginTop: 10 }}>
                  No findings in this stage. Gate passed cleanly.
                </p>
              )}
            </div>
          )}

          {(data.waivers?.active?.length > 0 || data.waivers?.expired?.length > 0) && (
            <div className="card">
              <h4>Policy Waivers ({data.policy_file})</h4>
              <div className="stack" style={{ marginTop: 8 }}>
                {(data.waivers.active || []).map((w) => (
                  <div key={w.id} className="dv-finding">
                    <div className="dv-finding-head">
                      <span className="oc oc-flaky">ACTIVE WAIVER</span>
                      <strong>{w.package}</strong>
                      <span className="chip mono">{w.id}</span>
                      <span className="muted small">expires {w.expires_at}</span>
                    </div>
                    <div className="small muted">{w.reason} (approved by {w.approved_by})</div>
                  </div>
                ))}
                {(data.waivers.expired || []).map((w) => (
                  <div key={w.id} className="dv-finding">
                    <div className="dv-finding-head">
                      <span className="oc oc-failed">EXPIRED</span>
                      <strong>{w.package}</strong>
                      <span className="chip mono">{w.id}</span>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {data.history?.length > 0 && (
            <div className="card">
              <h4>Scan History (Before → After)</h4>
              <table className="dv-table">
                <thead>
                  <tr>
                    <th>Time</th>
                    <th>Gate</th>
                    <th>Critical</th>
                    <th>High</th>
                    <th>Medium</th>
                    <th>Waived</th>
                  </tr>
                </thead>
                <tbody>
                  {data.history.slice(0, 8).map((h, i) => (
                    <tr key={i}>
                      <td className="small muted">{fmtTime(h.generated_at)}</td>
                      <td><span className={`oc oc-${STAGE_TONE[h.overall_status] || "none"}`}>{h.overall_status}</span></td>
                      <td>{h.critical}</td>
                      <td>{h.high}</td>
                      <td>{h.medium}</td>
                      <td>{h.waived}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ main
export default function DevOpsHealth({ repo, onAsk }) {
  const [view, setView] = useState("overview");
  const [overview, setOverview] = useState(null);
  const [repoHealth, setRepoHealth] = useState(null);
  const [report, setReport] = useState(null);
  const [error, setError] = useState(null);

  const load = useCallback((refreshRepo = false) => {
    setError(null);
    Promise.all([
      api.devops.overview(),
      api.devops.tests(),
      repo ? api.devops.repoHealth(repo, refreshRepo).catch(() => null) : Promise.resolve(null),
    ])
      .then(([o, r, rh]) => {
        setOverview(o);
        setReport(r);
        setRepoHealth(rh);
      })
      .catch(setError);
  }, [repo]);
  useEffect(() => {
    load();
  }, [load]);

  return (
    <div className="stack devops-health">
      <div className="card dv-header">
        <div>
          <h2>DevOps Health</h2>
          <p className="muted">
            Production reliability &amp; CI/CD security for ReadMind — a public platform where any developer can connect
            any GitHub repository, sanitize its history, and query it safely under real-world faults.
          </p>
        </div>
        <div className="segmented" role="tablist" aria-label="DevOps views">
          {VIEWS.map((v) => (
            <button key={v.id} type="button" role="tab" aria-selected={view === v.id} className={view === v.id ? "seg active" : "seg"} onClick={() => setView(v.id)}>
              {v.label}
            </button>
          ))}
        </div>
      </div>
      <ErrorNotice error={error} onRetry={load} />
      {view === "overview" && <Overview repoHealth={repoHealth} go={setView} onSanitized={(rh) => setRepoHealth(rh)} />}
      {view === "security" && <SecurityPipeline repo={repo} repoHealth={repoHealth} onUpdated={load} />}
      {view === "tests" && (report ? <Tests report={report} reload={load} /> : !error && <div className="card skeleton tall" />)}
      {view === "pipeline" && <Pipeline repoHealth={repoHealth} onRefresh={(r) => load(r)} />}
      {view === "deps" && <Deps repoHealth={repoHealth} />}
      {view === "faults" && <Faults />}
    </div>
  );
}
