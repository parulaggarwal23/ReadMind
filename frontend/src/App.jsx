import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import DevOpsHealth from "./components/DevOpsHealth";
import ErrorBoundary from "./components/ErrorBoundary";
import HealthBanner from "./components/HealthBanner";
import ModelPicker from "./components/ModelPicker";
import VersionBanner from "./components/VersionBanner";
import RepoSelector from "./components/RepoSelector";
import AskPanel from "./components/AskPanel";
import CompareView from "./components/CompareView";
import EvalDashboard from "./components/EvalDashboard";
import EvidenceDrawer from "./components/EvidenceDrawer";
import HeroExplanation from "./components/HeroExplanation";
import KnowledgeBaseView from "./components/KnowledgeBaseView";
import KubernetesDashboard from "./components/KubernetesDashboard";
import SourcegraphView from "./components/SourcegraphView";

const TABS = [
  { id: "knowledge", label: "Knowledge Base" },
  { id: "ask", label: "Ask" },
  { id: "compare", label: "Compare conditions" },
  { id: "eval", label: "Evaluation" },
  { id: "k8s", label: "☸️ Kubernetes & HPA" },
  { id: "sourcegraph", label: "🔎 Code Navigation" },
  { id: "devops", label: "🧪 DevOps Health" },
];

const POLL_MS = 60000; // DEV-07: was 12 s per tab, i.e. 300 GitHub calls/hour/tab

export default function App() {
  const [repos, setRepos] = useState([]);
  const [repo, setRepo] = useState("");
  const [tab, setTab] = useState("knowledge");
  const [health, setHealth] = useState(null);
  const [offline, setOffline] = useState(false);
  const [activeModel, setActiveModel] = useState(""); // DEV-05: chosen from /api/models, sent with each question
  const [error, setError] = useState("");
  const [syncError, setSyncError] = useState("");
  const [evidenceId, setEvidenceId] = useState(null);
  const [askPrefill, setAskPrefill] = useState(null);

  // Live GitHub Sync & Push Notification State
  const [pendingUpdate, setPendingUpdate] = useState(null);
  const [isSyncing, setIsSyncing] = useState(false);
  const [syncToast, setSyncToast] = useState("");

  const loadRepos = useCallback(() => {
    return api
      .repos()
      .then((list) => {
        setRepos(list);
        setError("");
        setRepo((cur) => (cur && list.some((r) => r.slug === cur) ? cur : list[0]?.slug || ""));
      })
      .catch((e) => setError(`Cannot load repositories: ${e.message}`));
  }, []);

  // Health + repos; retries automatically while the backend is offline (DEV-08 / DEV-15)
  const checkHealth = useCallback(() => {
    return api
      .health()
      .then((h) => {
        setHealth(h);
        setOffline((wasOffline) => {
          if (wasOffline) loadRepos();
          return false;
        });
      })
      .catch(() => {
        setHealth(null);
        setOffline(true);
      });
  }, [loadRepos]);

  useEffect(() => {
    checkHealth();
    loadRepos();
  }, [checkHealth, loadRepos]);

  useEffect(() => {
    const t = setInterval(checkHealth, offline ? 5000 : 30000);
    return () => clearInterval(t);
  }, [offline, checkHealth]);

  // DEV-07: poll for GitHub updates only while this tab is visible, every 60 s, backing off on errors
  // and when GitHub's quota is low. The backend also caches the check for all users.
  const backoff = useRef(1);
  useEffect(() => {
    if (!repo) return;
    let timer;
    let stopped = false;
    const schedule = (ms) => {
      clearTimeout(timer);
      if (!stopped) timer = setTimeout(check, ms);
    };
    const check = () => {
      if (document.visibilityState !== "visible") return; // resumes on visibilitychange
      api
        .checkUpdates(repo)
        .then((data) => {
          setPendingUpdate(data && data.has_updates ? data : null);
          if (data?.check_error === "GITHUB_RATE_LIMIT") {
            schedule(Math.max(POLL_MS, (data.retry_after || 300) * 1000));
          } else {
            backoff.current = 1;
            schedule(POLL_MS);
          }
        })
        .catch(() => {
          backoff.current = Math.min(backoff.current * 2, 16);
          schedule(POLL_MS * backoff.current);
        });
    };
    const onVisible = () => document.visibilityState === "visible" && check();
    document.addEventListener("visibilitychange", onVisible);
    check();
    return () => {
      stopped = true;
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [repo]);

  const handleSync = async () => {
    if (!repo || isSyncing) return;
    setIsSyncing(true);
    try {
      const res = await api.syncRepo(repo);
      setPendingUpdate(null);
      setSyncToast(res.message || "Knowledge Base successfully synchronized with latest changes!");
      setTimeout(() => setSyncToast(""), 6000);

      // Reload repos to refresh updated counts in UI
      await loadRepos();
    } catch (err) {
      setSyncError(`Sync failed: ${err.message}${err.hint ? ` — ${err.hint}` : ""}`);
      setTimeout(() => setSyncError(""), 8000);
    } finally {
      setIsSyncing(false);
    }
  };

  const handleDismiss = async () => {
    if (!repo) return;
    setPendingUpdate(null);
    try {
      await api.dismissUpdate(repo);
    } catch (err) {
      // non-critical
    }
  };

  const current = repos.find((r) => r.slug === repo);

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <div className="logo" aria-hidden>
            <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M9.5 2A2.5 2.5 0 0 1 12 4.5v15a2.5 2.5 0 0 1-4.96.44 2.5 2.5 0 0 1-2.96-3.08 3 3 0 0 1-.34-5.58 2.5 2.5 0 0 1 1.32-4.24 2.5 2.5 0 0 1 1.98-3A2.5 2.5 0 0 1 9.5 2Z" />
              <path d="M14.5 2A2.5 2.5 0 0 0 12 4.5v15a2.5 2.5 0 0 0 4.96.44 2.5 2.5 0 0 0 2.96-3.08 3 3 0 0 0 .34-5.58 2.5 2.5 0 0 0-1.32-4.24 2.5 2.5 0 0 0-1.98-3A2.5 2.5 0 0 0 14.5 2Z" />
            </svg>
          </div>
          <div>
            <h1>ReadMind</h1>
          </div>
        </div>
        <div className="topbar-right">
          <RepoSelector repos={repos} value={repo} onChange={setRepo} />
          <ModelPicker value={activeModel} onChange={setActiveModel} online={!offline && !!health} />
        </div>
      </header>

      <HealthBanner health={health} offline={offline} onRetry={checkHealth} />
      <VersionBanner />

      {/* 🔔 Live GitHub Update Notification Banner */}
      {pendingUpdate && (
        <div className="update-notification-banner">
          <div className="update-banner-left">
            <span className="update-bell">🔔</span>
            <div className="update-text-block">
              <div className="update-title">
                <strong>New code pushed to GitHub:</strong> <code className="update-repo-badge">{pendingUpdate.slug || repo}</code>
                {pendingUpdate.commit?.sha && <span className="update-sha">[{pendingUpdate.commit.sha.slice(0, 7)}]</span>}
              </div>
              <div className="update-commit-desc">
                "{pendingUpdate.commit?.message || "New commit detected on remote"}"
                {pendingUpdate.commit?.author && <span className="update-author"> · by {pendingUpdate.commit.author}</span>}
              </div>
            </div>
          </div>

          <div className="update-banner-actions">
            <button 
              className="sync-action-btn"
              onClick={handleSync}
              disabled={isSyncing}
            >
              {isSyncing ? "⏳ Syncing & Ingesting..." : "🔄 Refresh & Sync Knowledge Base"}
            </button>
            <button 
              className="dismiss-banner-btn"
              onClick={handleDismiss}
              title="Dismiss notification"
            >
              ✕
            </button>
          </div>
        </div>
      )}

      {syncError && (
        <div className="alert error" role="alert">
          {syncError}
        </div>
      )}

      {/* Sync Success Toast */}
      {syncToast && (
        <div className="sync-success-toast">
          <span>✅ {syncToast}</span>
          <button onClick={() => setSyncToast("")}>✕</button>
        </div>
      )}

      <nav className="tabs" role="tablist">
        {TABS.map((t) => (
          <button
            key={t.id}
            role="tab"
            aria-selected={tab === t.id}
            className={tab === t.id ? "tab active" : "tab"}
            onClick={() => setTab(t.id)}
          >
            {t.label}
          </button>
        ))}
        {current && (
          <span className="repo-stats">
            {Object.entries(current.counts)
              .map(([k, v]) => `${v.toLocaleString()} ${k}`)
              .join(" · ")}
          </span>
        )}
      </nav>

      <main>
        {error && !offline && <div className="alert error">{error}</div>}
        {/* DEV-14: the Knowledge Base tab always renders, so an empty deployment can add its first repo */}
        <div hidden={tab !== "knowledge"}>
          <ErrorBoundary name="Knowledge Base" resetKey={repo}>
            <KnowledgeBaseView currentRepo={current} repos={repos} onSelectRepo={setRepo} onReposChanged={loadRepos} />
          </ErrorBoundary>
        </div>
        {!repo && (tab === "ask" || tab === "compare") && (
          <div className="alert">
            No repository indexed yet — add one in the <button type="button" className="linklike" onClick={() => setTab("knowledge")}>Knowledge Base</button> tab.
          </div>
        )}
        {repo && (
          <>
            <div hidden={tab !== "ask"}>
              <ErrorBoundary name="Ask" resetKey={repo}>
                <AskPanel repo={repo} model={activeModel} onCite={setEvidenceId} prefill={askPrefill} />
              </ErrorBoundary>
            </div>
            <div hidden={tab !== "compare"}>
              <ErrorBoundary name="Compare" resetKey={repo}>
                <CompareView repo={repo} model={activeModel} onCite={setEvidenceId} />
              </ErrorBoundary>
            </div>
          </>
        )}
        {tab === "eval" && (
          <ErrorBoundary name="Evaluation">
            <EvalDashboard />
          </ErrorBoundary>
        )}
        {tab === "k8s" && (
          <ErrorBoundary name="Kubernetes">
            <KubernetesDashboard />
          </ErrorBoundary>
        )}
        <div hidden={tab !== "sourcegraph"}>
          <ErrorBoundary name="Code Navigation">
            <SourcegraphView
              repo={repo}
              onAskWhy={(q) => {
                setAskPrefill({ question: q, at: Date.now() });
                setTab("ask");
              }}
            />
          </ErrorBoundary>
        </div>
        {tab === "devops" && (
          <ErrorBoundary name="DevOps Health">
            <DevOpsHealth repo={repo} onAsk={(q) => { setAskPrefill({ question: q, at: Date.now() }); setTab("ask"); }} />
          </ErrorBoundary>
        )}
      </main>

      {evidenceId && (
        <ErrorBoundary name="Evidence" resetKey={evidenceId}>
        <EvidenceDrawer
          repo={repo}
          docId={evidenceId}
          onNavigate={setEvidenceId}
          onClose={() => setEvidenceId(null)}
        />
        </ErrorBoundary>
      )}
    </div>
  );
}
