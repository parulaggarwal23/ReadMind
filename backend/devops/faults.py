"""Fault injection ("Fault Lab") — reproduce production failures on demand.

Each fault makes one external dependency fail the way it really fails in production, so you can watch
how ReadMind behaves for the user (and so tests can assert that behaviour):

    llm_quota            Gemini answers 429 RESOURCE_EXHAUSTED (free-tier quota used up)
    llm_outage           Gemini answers 503 UNAVAILABLE (provider overloaded)
    llm_auth             Gemini answers 401/403 API key invalid (bad or placeholder secret)
    llm_slow             every LLM call takes N extra seconds (value = seconds)
    vector_db_down       ChromaDB / the index cannot be opened
    github_rate_limited  GitHub answers 403 with X-RateLimit-Remaining: 0
    github_down          GitHub API unreachable (connection error)

Enabled with DEVOPS_FAULTS_ENABLED=true (default in dev / docker compose, false in k8s/configmap.yaml).
State is per process: in a multi-replica deployment only the pod that received the toggle is affected.
"""
from __future__ import annotations

import os
import threading
import time

FAULTS_ENABLED = os.getenv("DEVOPS_FAULTS_ENABLED", "true").lower() == "true"

CATALOG = {
    "llm_quota": {
        "label": "LLM quota exhausted (429)",
        "dependency": "Gemini API",
        "user_sees_before": "Spinner for up to a minute while the backend retried across 4 models, then a raw "
                            "'ClientError: 429 RESOURCE_EXHAUSTED ...' string.",
        "user_sees_now": "A clear 'AI quota used up — try again in N s' message after a single attempt; "
                         "no retry storm that burns more quota.",
        "issue": "DEV-06",
    },
    "llm_outage": {
        "label": "LLM provider outage (503)",
        "dependency": "Gemini API",
        "user_sees_before": "Long wait, then a raw provider error.",
        "user_sees_now": "Bounded retries with backoff inside a time budget, then 'AI provider is temporarily "
                         "unavailable'.",
        "issue": "DEV-06",
    },
    "llm_auth": {
        "label": "Invalid / placeholder API key",
        "dependency": "Gemini API + k8s Secret",
        "user_sees_before": "Every question fails with a raw 403; health check still said 'ok'.",
        "user_sees_now": "Readiness check fails (pod gets no traffic), the UI warns before the user asks, and "
                         "errors say 'LLM API key is invalid — check the GEMINI_API_KEY secret'.",
        "issue": "DEV-08",
    },
    "llm_slow": {
        "label": "Slow LLM (adds seconds)",
        "dependency": "Gemini API",
        "default_value": 8,
        "user_sees_before": "Unbounded wait; nginx cut the request after 300 s.",
        "user_sees_now": "Calls are bounded by LLM_DEADLINE_S and return 504 'AI took too long'.",
        "issue": "DEV-06",
    },
    "vector_db_down": {
        "label": "Vector DB / index unavailable",
        "dependency": "ChromaDB",
        "user_sees_before": "500 Internal Server Error.",
        "user_sees_now": "503 'Search index is unavailable' with a hint, and readiness reports it.",
        "issue": "DEV-09",
    },
    "github_rate_limited": {
        "label": "GitHub API rate-limited",
        "dependency": "GitHub REST API",
        "user_sees_before": "'Verify & Add' said the repo was valid, ingestion failed ~20 min later.",
        "user_sees_now": "'GitHub rate limit reached — resets at HH:MM'. Update polling pauses until reset.",
        "issue": "DEV-03",
    },
    "github_down": {
        "label": "GitHub unreachable",
        "dependency": "GitHub REST API",
        "user_sees_before": "Silent: update banner never appears; verify may hang.",
        "user_sees_now": "Verify falls back to git ls-remote and says so; update checks back off.",
        "issue": "DEV-07",
    },
}

_lock = threading.Lock()
_state: dict[str, dict] = {}


class InjectedFault(Exception):
    """Raised by an injected fault. The message mimics the real provider error text on purpose,
    so the production error-classification code path is exercised, not a test-only branch."""


def list_faults() -> list[dict]:
    with _lock:
        return [{"name": k, **v, "enabled": k in _state, "value": _state.get(k, {}).get("value")}
                for k, v in CATALOG.items()]


def set_fault(name: str, enabled: bool, value=None) -> dict:
    if name not in CATALOG:
        raise KeyError(name)
    with _lock:
        if enabled:
            _state[name] = {"value": value if value is not None else CATALOG[name].get("default_value"),
                            "since": time.time()}
        else:
            _state.pop(name, None)
    return {"name": name, "enabled": enabled}


def reset() -> None:
    with _lock:
        _state.clear()


def active(name: str) -> bool:
    return FAULTS_ENABLED and name in _state


def value(name: str, default=None):
    with _lock:
        return (_state.get(name) or {}).get("value", default)


def check_llm() -> None:
    """Hook called at the start of every LLM provider call."""
    if not FAULTS_ENABLED or not _state:
        return
    if active("llm_slow"):
        time.sleep(float(value("llm_slow", 8) or 0))
    if active("llm_auth"):
        raise InjectedFault("403 PERMISSION_DENIED. API key not valid. Please pass a valid API key. (injected)")
    if active("llm_quota"):
        raise InjectedFault("429 RESOURCE_EXHAUSTED. You exceeded your current quota. Please retry in 37s. "
                            "(injected)")
    if active("llm_outage"):
        raise InjectedFault("503 UNAVAILABLE. The model is overloaded. Please try again later. (injected)")


def check_vector_db() -> None:
    if active("vector_db_down"):
        raise InjectedFault("chromadb: could not connect to tenant default_tenant (injected)")
