const BASE = import.meta.env.VITE_API_URL || "/api";

// The commit this UI was built from (DEV-11); set by the Docker build arg GIT_SHA
export const UI_VERSION = import.meta.env.VITE_GIT_SHA || "dev";
// Backend features this UI relies on; a backend without them is older than the UI
export const REQUIRED_FEATURES = ["ask.model", "ingest.jobs", "errors.v2"];

/**
 * Every backend call goes through here (DEV-15). Errors always become an ApiError with a readable
 * message, a stable code and a hint — also when the response is an HTML gateway page from nginx,
 * when the network is down, or when the request takes too long.
 */
export class ApiError extends Error {
  constructor({ message, status = 0, code = "ERROR", hint = "", retryAfter = null, detail = null }) {
    super(message);
    this.status = status;
    this.code = code;
    this.hint = hint;
    this.retryAfter = retryAfter;
    this.detail = detail;
  }
}

const GATEWAY = {
  502: "The ReadMind server is not responding (502 Bad Gateway).",
  503: "The ReadMind server is temporarily unavailable (503).",
  504: "The server took too long to answer (504 Gateway Timeout).",
};

async function request(path, { timeoutMs = 120000, ...options } = {}) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  let res;
  try {
    res = await fetch(BASE + path, {
      headers: { "Content-Type": "application/json" },
      signal: ctrl.signal,
      ...options,
    });
  } catch (e) {
    clearTimeout(timer);
    if (e.name === "AbortError") {
      throw new ApiError({ message: `No answer from the server after ${Math.round(timeoutMs / 1000)} s.`,
        code: "CLIENT_TIMEOUT", hint: "The server may be overloaded. Try again in a moment." });
    }
    throw new ApiError({ message: "Cannot reach the ReadMind server.", code: "NETWORK",
      hint: "Check that the backend is running and your connection is up." });
  }
  clearTimeout(timer);

  const text = await res.text();
  let body = null;
  try {
    body = text ? JSON.parse(text) : null;
  } catch {
    body = null; // HTML error page from a proxy, or an empty body
  }

  if (!res.ok) {
    const d = body?.detail;
    const retryAfter = Number(res.headers.get("Retry-After")) || d?.retry_after || null;
    if (d && typeof d === "object") {
      throw new ApiError({ message: d.message || res.statusText, status: res.status, code: d.code || `HTTP_${res.status}`,
        hint: d.hint || "", retryAfter, detail: d });
    }
    if (typeof d === "string") {
      throw new ApiError({ message: d, status: res.status, code: `HTTP_${res.status}`, retryAfter });
    }
    throw new ApiError({
      message: GATEWAY[res.status] || `Request failed: HTTP ${res.status} ${res.statusText}`,
      status: res.status, code: `HTTP_${res.status}`, retryAfter,
      hint: GATEWAY[res.status] ? "The backend may be restarting or overloaded. Try again in a few seconds." : "",
    });
  }
  if (body === null && text) {
    throw new ApiError({ message: "The server sent an unexpected (non-JSON) response.", status: res.status,
      code: "BAD_RESPONSE", hint: "A proxy may be misconfigured, or the UI and backend versions differ." });
  }
  return body;
}

export const api = {
  health: () => request("/health"),
  repos: () => request("/repos"),
  ask: (body) => request("/ask", { method: "POST", body: JSON.stringify(body) }),
  compare: (body) => request("/compare", { method: "POST", body: JSON.stringify(body) }),
  evidence: (repo, id) =>
    request(`/evidence?repo=${encodeURIComponent(repo)}&id=${encodeURIComponent(id)}`),
  evalSummary: () => request("/eval/summary"),
  evalResults: () => request("/eval/results"),
  checkUpdates: (slug) => request(`/repos/${slug}/check-updates`, { timeoutMs: 15000 }),
  dismissUpdate: (slug) => request(`/repos/${slug}/dismiss-update`, { method: "POST" }),
  simulatePush: (slug, body = {}) => request(`/repos/${slug}/simulate-push`, { method: "POST", body: JSON.stringify(body) }),
  syncRepo: (slug) => request(`/repos/${slug}/sync`, { method: "POST" }),
  artifactUrl: (path) => `${BASE}/devops/artifact?path=${encodeURIComponent(path)}`,
  k8sStatus: () => request("/k8s/status"),
  k8sSimulateLoad: () => request("/k8s/simulate-load", { method: "POST" }),
  k8sResetLoad: () => request("/k8s/reset-load", { method: "POST" }),
  k8sManifests: () => request("/k8s/manifests"),
  engines: () => request("/engines"),
  models: () => request("/models"),
  version: () => request("/version", { timeoutMs: 10000 }),
  healthReady: () => request("/health/ready", { timeoutMs: 10000 }).catch((e) => e.detail || Promise.reject(e)),
  verifyRepo: (repo) => request(`/repos/verify-github?repo=${encodeURIComponent(repo)}`, { timeoutMs: 30000 }),
  ingest: (repo) => request("/ingest", { method: "POST", body: JSON.stringify({ repo }) }),
  ingestJob: (id) => request(`/ingest/jobs/${id}`, { timeoutMs: 15000 }),
  ingestJobs: () => request("/ingest/jobs", { timeoutMs: 15000 }),
  deleteRepo: (slug) => request(`/repos/${encodeURIComponent(slug)}`, { method: "DELETE" }),
  sampleChunks: (slug, skip, limit, type) =>
    request(`/repos/${encodeURIComponent(slug)}/sample-chunks?skip=${skip}&limit=${limit}${type ? `&type=${encodeURIComponent(type)}` : ""}`),
  sampleEmbeddings: (slug, skip, limit) =>
    request(`/repos/${encodeURIComponent(slug)}/sample-embeddings?skip=${skip}&limit=${limit}`),
  devops: {
    overview: () => request("/devops/overview"),
    tests: () => request("/devops/tests"),
    pipeline: (refresh = false) => request(`/devops/pipeline${refresh ? "?refresh=true" : ""}`, { timeoutMs: 60000 }),
    dependencies: () => request("/devops/dependencies"),
    repoHealth: (slug, refresh = false) =>
      request(`/devops/repo/${encodeURIComponent(slug)}${refresh ? "?refresh=true" : ""}`, { timeoutMs: 30000 }),
    sanitizeRepo: (slug) =>
      request(`/devops/repo/${encodeURIComponent(slug)}/sanitize`, { method: "POST", timeoutMs: 60000 }),
    security: () => request("/devops/security", { timeoutMs: 60000 }),
    runSecurity: (tests = false) => request(`/devops/security/run${tests ? "?tests=true" : ""}`, { method: "POST" }),
    runSecurityStatus: () => request("/devops/security/run"),
    run: (frontend = false) => request(`/devops/run${frontend ? "?frontend=true" : ""}`, { method: "POST" }),
    runStatus: () => request("/devops/run"),
    faults: () => request("/devops/faults"),
    setFault: (name, enabled, value) =>
      request("/devops/faults", { method: "POST", body: JSON.stringify({ name, enabled, value }) }),
    resetFaults: () => request("/devops/faults/reset", { method: "POST" }),
  },
  sourcegraphStatus: () => request("/sourcegraph/status"),
  sourcegraphSearch: (body) => request("/sourcegraph/search", { method: "POST", body: JSON.stringify(body) }),
  sourcegraphLinks: (repo, id) =>
    request(`/sourcegraph/links?repo=${encodeURIComponent(repo)}&id=${encodeURIComponent(id)}`),
};

// RAG engine: ReadMind's own pipeline, or the same retrieval run through LangChain / LlamaIndex
export const ENGINES = [
  { id: "native", label: "ReadMind" },
  { id: "langchain", label: "LangChain" },
  { id: "llamaindex", label: "LlamaIndex" },
];

// Fixed order + fixed colour per condition (colour follows the condition, never its rank)
export const CONDITIONS = [
  { id: "llm_only", label: "LLM only", short: "LLM only", color: "var(--series-1)" },
  { id: "code_only", label: "LLM + current code", short: "+ Code", color: "var(--series-2)" },
  { id: "full_history", label: "LLM + code + history (RAG)", short: "+ History", color: "var(--series-3)" },
];

export const TYPE_LABELS = {
  code: "Code",
  doc: "Docs",
  commit: "Commit",
  issue: "Issue",
  pr: "Pull request",
  review: "Review",
};
