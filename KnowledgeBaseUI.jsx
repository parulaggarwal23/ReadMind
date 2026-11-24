/**
 * KnowledgeBaseUI.jsx — Standalone, copy-paste ready component
 *
 * Shows exactly what's in the screenshot:
 *   • Header with total counts
 *   • Add Your Own Repository input + Verify & Add button
 *   • Currently Loaded Repositories tabs
 *   • Knowledge Base Stats heading + Delete Repo button
 *   • 5 category cards (Source Code & Docs, Git Commits, Pull Requests, GitHub Issues, Code Reviews)
 *
 * HOW TO USE IN YOUR PROJECT
 * --------------------------
 * 1. Copy this file into your project.
 * 2. Render it:
 *      import KnowledgeBaseUI from "./KnowledgeBaseUI";
 *      <KnowledgeBaseUI />
 * 3. Wire up the 4 API calls at the bottom of this file to your real backend,
 *    or keep the mock data to see the UI immediately.
 * 4. The CSS is inlined via a <style> tag — no external stylesheet needed.
 */

import React from "react";

/* ─────────────────────────────────────────────
   MOCK DATA  (replace with real API calls)
───────────────────────────────────────────── */
const MOCK_REPOS = [
  {
    slug: "CHERIoT-Platform__cheriot-rtos",
    counts: { code: 1500, doc: 529, commit: 1026, pr: 400, issue: 119, review: 1319 },
  },
  {
    slug: "KDE__kio",
    counts: { code: 900, doc: 200, commit: 600, pr: 120, issue: 50, review: 400 },
  },
  {
    slug: "actualbudget__actual",
    counts: { code: 1100, doc: 310, commit: 800, pr: 250, issue: 90, review: 700 },
  },
  {
    slug: "infiniflow__ragflow",
    counts: { code: 1300, doc: 420, commit: 950, pr: 310, issue: 100, review: 900 },
  },
  {
    slug: "seL4__seL4",
    counts: { code: 750, doc: 180, commit: 500, pr: 90, issue: 40, review: 300 },
  },
];

/* ─────────────────────────────────────────────
   API HELPERS  (replace bodies with real fetch)
───────────────────────────────────────────── */
async function apiVerifyRepo(repoSlug) {
  // Replace with: const r = await fetch(`/api/repos/verify-github?repo=${encodeURIComponent(repoSlug)}`); return r.json();
  return { valid: true, repo: repoSlug };
}

async function apiIngestRepo(repoSlug) {
  // Replace with: const r = await fetch("/api/ingest", { method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({repo: repoSlug}) }); return r.ok;
  return true;
}

async function apiDeleteRepo(repoSlug) {
  // Replace with: const r = await fetch(`/api/repos/${repoSlug}`, { method:"DELETE" }); return r.ok;
  return true;
}

async function apiFetchRepos() {
  // Replace with: const r = await fetch("/api/repos"); return r.json();
  return MOCK_REPOS;
}

/* ─────────────────────────────────────────────
   MAIN COMPONENT
───────────────────────────────────────────── */
export default function KnowledgeBaseUI() {
  const [repos, setRepos] = React.useState(MOCK_REPOS);
  const [currentSlug, setCurrentSlug] = React.useState(MOCK_REPOS[0].slug);
  const [repoInput, setRepoInput] = React.useState("");
  const [isValidating, setIsValidating] = React.useState(false);
  const [successMsg, setSuccessMsg] = React.useState("");

  const currentRepo = repos.find((r) => r.slug === currentSlug) || repos[0];
  const { counts = {} } = currentRepo;
  const codeDocsCount = (counts.code || 0) + (counts.doc || 0);

  // Total counts across all repos for the header bar
  const totals = repos.reduce(
    (acc, r) => {
      acc.code += (r.counts.code || 0) + (r.counts.doc || 0);
      acc.commit += r.counts.commit || 0;
      acc.issue += r.counts.issue || 0;
      acc.pr += r.counts.pr || 0;
      acc.review += r.counts.review || 0;
      return acc;
    },
    { code: 0, commit: 0, issue: 0, pr: 0, review: 0 }
  );

  const dataSources = [
    {
      title: "Source Code & Docs",
      icon: "📄",
      count: codeDocsCount,
      description: "Functions, classes, and documentation extracted directly from the repository files.",
      color: "#256abf",
      label: "Explore Source Code & Docs",
    },
    {
      title: "Git Commits",
      icon: "📦",
      count: counts.commit || 0,
      description: "Historical commit messages and code diffs showing how the code evolved over time.",
      color: "#b3561f",
      label: "Explore Git Commits",
    },
    {
      title: "Pull Requests",
      icon: "🔄",
      count: counts.pr || 0,
      description: "PR titles, descriptions, and the discussions that happened before code was merged.",
      color: "#118057",
      label: "Explore Pull Requests",
    },
    {
      title: "GitHub Issues",
      icon: "🐛",
      count: counts.issue || 0,
      description: "Bug reports, feature requests, and developer conversations about problems.",
      color: "#a33b72",
      label: "Explore GitHub Issues",
    },
    {
      title: "Code Reviews",
      icon: "👀",
      count: counts.review || 0,
      description: "Inline comments left by reviewers on specific lines of code.",
      color: "#8a6a00",
      label: "Explore Code Reviews",
    },
  ];

  // Parse a GitHub URL or "owner/repo" string into "owner/repo"
  function parseRepoInput(raw) {
    let trimmed = raw.trim();
    if (trimmed.includes("github.com/")) {
      try {
        const url = new URL(trimmed.startsWith("http") ? trimmed : `https://${trimmed}`);
        const parts = url.pathname.split("/").filter(Boolean);
        if (parts.length >= 2) return `${parts[0]}/${parts[1]}`;
      } catch {
        trimmed = trimmed.split("github.com/")[1].split("/").slice(0, 2).join("/");
      }
    }
    if (trimmed.endsWith(".git")) trimmed = trimmed.slice(0, -4);
    return trimmed;
  }

  async function handleVerify() {
    const slug = parseRepoInput(repoInput);
    if (!slug || !slug.includes("/")) {
      alert("Please enter a valid repository (e.g. facebook/react)");
      return;
    }
    setIsValidating(true);
    setSuccessMsg("");
    try {
      const verify = await apiVerifyRepo(slug);
      if (!verify.valid) {
        alert(verify.error || `❌ Could not verify '${slug}' on GitHub.`);
        return;
      }
      const ok = await apiIngestRepo(verify.repo || slug);
      if (ok) {
        setSuccessMsg(`✓ Successfully verified and added '${slug}' to the knowledge base!`);
        setRepoInput("");
        // Refresh repos list
        const fresh = await apiFetchRepos();
        setRepos(fresh);
        setCurrentSlug((fresh[0] || {}).slug || currentSlug);
      } else {
        alert("⚠️ Ingestion failed. Check backend logs.");
      }
    } catch (e) {
      alert("Network error: " + e.message);
    } finally {
      setIsValidating(false);
    }
  }

  async function handleDelete() {
    if (!window.confirm(`Remove ${currentRepo.slug} from the Knowledge Base?`)) return;
    const ok = await apiDeleteRepo(currentRepo.slug);
    if (ok) {
      const updated = repos.filter((r) => r.slug !== currentRepo.slug);
      setRepos(updated);
      setCurrentSlug((updated[0] || {}).slug || "");
    } else {
      alert("Failed to delete repository.");
    }
  }

  return (
    <>
      <style>{CSS}</style>
      <div className="kb-root">
        {/* ── Top header bar ── */}
        <div className="kb-topbar">
          <nav className="kb-nav">
            <span className="kb-nav-item active">Knowledge Base</span>
            <span className="kb-nav-item">Ask</span>
            <span className="kb-nav-item">Evaluation &amp; Ablation</span>
          </nav>
          <div className="kb-stats-bar">
            <span>{totals.code.toLocaleString()} code</span>
            <span className="dot">·</span>
            <span>{totals.commit.toLocaleString()} commit</span>
            <span className="dot">·</span>
            <span>{totals.issue.toLocaleString()} issue</span>
            <span className="dot">·</span>
            <span>{totals.pr.toLocaleString()} pr</span>
            <span className="dot">·</span>
            <span>{totals.review.toLocaleString()} review</span>
          </div>
        </div>

        <div className="kb-body">
          {/* ── Add Repository ── */}
          <div className="kb-card">
            <h3 className="kb-add-title">✨ Add Your Own Repository</h3>
            <p className="kb-add-sub">
              Enter a public GitHub repository link to download its complete history into the Knowledge Base.
            </p>
            <div className="kb-add-row">
              <input
                type="text"
                className="kb-input"
                placeholder="e.g. parulaggarwal23/PolicyPal-AI"
                value={repoInput}
                onChange={(e) => setRepoInput(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && handleVerify()}
              />
              <button
                className="kb-btn-primary"
                onClick={handleVerify}
                disabled={isValidating}
              >
                {isValidating ? "Downloading… (1-3 min)" : "Verify & Add"}
              </button>
            </div>
            {successMsg && <div className="kb-success">{successMsg}</div>}
          </div>

          {/* ── Repo Tabs ── */}
          <div className="kb-card">
            <h3 className="kb-section-title">Currently Loaded Repositories</h3>
            <div className="kb-tabs">
              {repos.map((r) => (
                <button
                  key={r.slug}
                  className={`kb-tab ${currentSlug === r.slug ? "active" : ""}`}
                  onClick={() => setCurrentSlug(r.slug)}
                >
                  {r.slug}
                </button>
              ))}
            </div>
          </div>

          {/* ── Stats heading ── */}
          <div className="kb-card kb-stats-heading">
            <div>
              <h2 className="kb-stats-title">
                Knowledge Base Stats:&nbsp;
                <code>{currentRepo.slug}</code>
              </h2>
              <p className="kb-muted">
                Click on any category card below to inspect all its indexed records in detail.
              </p>
            </div>
            <button className="kb-btn-delete" onClick={handleDelete}>
              🗑️ Delete Repo
            </button>
          </div>

          {/* ── 5 Category Cards ── */}
          <div className="kb-grid">
            {dataSources.map((src, i) => (
              <div
                key={i}
                className="kb-card kb-data-card"
                style={{ borderTop: `4px solid ${src.color}` }}
              >
                <div className="kb-data-header">
                  <span className="kb-data-icon">{src.icon}</span>
                  <h3 className="kb-data-title">{src.title}</h3>
                </div>
                <div className="kb-data-count" style={{ color: src.color }}>
                  {src.count.toLocaleString()}&nbsp;
                  <span className="kb-data-unit">items</span>
                </div>
                <p className="kb-data-desc">{src.description}</p>
                <div className="kb-data-footer" style={{ color: src.color }}>
                  <span>{src.label}</span>
                  <span>View →</span>
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>
    </>
  );
}

/* ─────────────────────────────────────────────
   STYLES  (all self-contained, no external CSS)
───────────────────────────────────────────── */
const CSS = `
  .kb-root {
    min-height: 100vh;
    background: #111110;
    color: #f3f2ec;
    font-family: Inter, system-ui, -apple-system, "Segoe UI", sans-serif;
    font-size: 15px;
    line-height: 1.55;
    -webkit-font-smoothing: antialiased;
  }

  /* Top bar */
  .kb-topbar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 32px;
    height: 52px;
    border-bottom: 1px solid #2a2a28;
    background: #17171600;
    position: sticky;
    top: 0;
    z-index: 10;
    backdrop-filter: blur(8px);
  }
  .kb-nav { display: flex; gap: 0; }
  .kb-nav-item {
    padding: 14px 18px;
    font-size: 14px;
    color: #8d8c84;
    cursor: pointer;
    border-bottom: 2px solid transparent;
    transition: color 0.15s;
  }
  .kb-nav-item.active {
    color: #f3f2ec;
    border-bottom-color: #3987e5;
  }
  .kb-nav-item:hover { color: #c3c2b7; }

  .kb-stats-bar {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 13px;
    color: #8d8c84;
  }
  .kb-stats-bar .dot { color: #3f3f3c; }

  /* Body */
  .kb-body {
    max-width: 1200px;
    margin: 0 auto;
    padding: 28px 32px;
    display: flex;
    flex-direction: column;
    gap: 16px;
  }

  /* Generic card */
  .kb-card {
    background: #1a1a19;
    border: 1px solid #2a2a28;
    border-radius: 12px;
    padding: 24px;
  }

  /* Add repo section */
  .kb-add-title { margin: 0 0 6px; color: #3987e5; font-size: 16px; }
  .kb-add-sub   { margin: 0 0 16px; font-size: 14px; color: #8d8c84; }
  .kb-add-row   { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }

  .kb-input {
    flex: 1;
    max-width: 380px;
    padding: 9px 14px;
    background: #232321;
    border: 1px solid #3a3a38;
    border-radius: 8px;
    color: #f3f2ec;
    font-size: 14px;
    outline: none;
    transition: border-color 0.15s;
  }
  .kb-input::placeholder { color: #5a5a54; }
  .kb-input:focus { border-color: #3987e5; }

  .kb-btn-primary {
    padding: 9px 20px;
    background: #3987e5;
    color: #fff;
    border: none;
    border-radius: 8px;
    font-size: 14px;
    font-weight: 600;
    cursor: pointer;
    transition: background 0.15s;
    white-space: nowrap;
  }
  .kb-btn-primary:hover:not(:disabled) { background: #2a78d6; }
  .kb-btn-primary:disabled { opacity: 0.6; cursor: not-allowed; }

  .kb-success {
    margin-top: 12px;
    padding: 10px 14px;
    background: rgba(31, 120, 71, 0.18);
    border: 1px solid rgba(63, 191, 114, 0.3);
    border-radius: 8px;
    color: #3fbf72;
    font-size: 14px;
  }

  /* Repo tabs */
  .kb-section-title { margin: 0 0 16px; font-size: 15px; font-weight: 600; }
  .kb-tabs { display: flex; gap: 10px; flex-wrap: wrap; }
  .kb-tab {
    padding: 8px 16px;
    background: #232321;
    color: #c3c2b7;
    border: 1px solid #3a3a38;
    border-radius: 8px;
    font-size: 13px;
    font-weight: 600;
    cursor: pointer;
    transition: all 0.15s;
  }
  .kb-tab:hover { background: #2c2c2a; color: #f3f2ec; }
  .kb-tab.active {
    background: #3987e5;
    color: #fff;
    border-color: #3987e5;
  }

  /* Stats heading row */
  .kb-stats-heading {
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 12px;
  }
  .kb-stats-title {
    margin: 0 0 4px;
    font-size: 18px;
    font-weight: 700;
  }
  .kb-stats-title code {
    background: #232321;
    padding: 2px 8px;
    border-radius: 6px;
    font-family: "JetBrains Mono", ui-monospace, monospace;
    font-size: 0.85em;
  }
  .kb-muted { margin: 0; font-size: 13px; color: #8d8c84; }

  .kb-btn-delete {
    padding: 8px 14px;
    background: rgba(239, 68, 68, 0.12);
    color: #ef4444;
    border: 1px solid rgba(239, 68, 68, 0.3);
    border-radius: 8px;
    font-size: 13px;
    font-weight: 600;
    cursor: pointer;
    transition: background 0.15s;
    white-space: nowrap;
  }
  .kb-btn-delete:hover { background: rgba(239, 68, 68, 0.22); }

  /* 5-card grid */
  .kb-grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
    gap: 16px;
  }

  .kb-data-card {
    display: flex;
    flex-direction: column;
    padding: 20px;
    cursor: pointer;
    transition: transform 0.15s, box-shadow 0.15s;
  }
  .kb-data-card:hover {
    transform: translateY(-2px);
    box-shadow: 0 8px 24px rgba(0,0,0,0.35);
  }

  .kb-data-header {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-bottom: 10px;
  }
  .kb-data-icon { font-size: 18px; }
  .kb-data-title { margin: 0; font-size: 14px; font-weight: 600; color: #c3c2b7; }

  .kb-data-count {
    font-size: 32px;
    font-weight: 800;
    line-height: 1.1;
    margin-bottom: 10px;
  }
  .kb-data-unit { font-size: 14px; color: #8d8c84; font-weight: 400; }

  .kb-data-desc {
    font-size: 13px;
    color: #8d8c84;
    line-height: 1.5;
    margin: 0 0 auto;
    flex: 1;
  }

  .kb-data-footer {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-top: 16px;
    padding-top: 12px;
    border-top: 1px dashed #2f2f2c;
    font-size: 12px;
    font-weight: 600;
  }

  @media (max-width: 640px) {
    .kb-body { padding: 16px; }
    .kb-topbar { padding: 0 16px; }
    .kb-grid { grid-template-columns: 1fr 1fr; }
    .kb-stats-bar { display: none; }
  }
`;
