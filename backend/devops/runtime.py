"""Runtime health, warm-up and version info for the backend.

DEV-08  /api/health always answered {"status": "ok"}. Kubernetes and docker compose therefore sent
        traffic to pods with a missing/placeholder API key, an unwritable data volume or an unreachable
        vector store, and every user question failed. Now there are two probes:
          /api/health/live   process is up (liveness — restart only if this fails)
          /api/health/ready  dependencies usable (readiness — no traffic until this passes)
DEV-10  New pods (autoscaling) downloaded the embedding + reranker models on their first request and
        the liveness probe killed them mid-download. Models are now baked into the image, a startup
        probe allows for slow starts, and warm-up runs in the background before the pod is ready.
DEV-11  /api/version exposes the build's git SHA so the UI can detect a frontend/backend version skew.
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from config import DATA_DIR, EMBED_MODEL, GITHUB_TOKEN, INDEX_DIR, LLM_MODEL, LLM_PROVIDER, USE_RERANKER

STARTED_AT = time.time()
VERSION = {
    "version": os.getenv("APP_VERSION", "dev"),
    "git_sha": os.getenv("GIT_SHA", "dev"),
    "built_at": os.getenv("BUILD_TIME", ""),
    # API features this backend provides; the UI checks for the ones it needs (version-skew guard)
    "features": ["ask.model", "ingest.jobs", "health.ready", "models", "devops", "errors.v2"],
}

_warm = {"state": "pending", "detail": "", "started": None, "finished": None, "steps": []}


def warm_up() -> None:
    """Load models (and optionally indexes) once, in the background, before the pod is marked ready."""
    if os.getenv("WARMUP", "true").lower() != "true":
        _warm.update(state="skipped", detail="WARMUP=false")
        return

    def run():
        _warm.update(state="running", started=time.time())
        try:
            if EMBED_MODEL != "hash":
                t = time.time()
                from rag.embeddings import embed_query
                embed_query("warm up")
                _warm["steps"].append({"step": f"embedding model {EMBED_MODEL}", "s": round(time.time() - t, 1)})
            if USE_RERANKER and EMBED_MODEL != "hash":
                t = time.time()
                from rag.retriever import _reranker
                _reranker()
                _warm["steps"].append({"step": "reranker", "s": round(time.time() - t, 1)})
            if os.getenv("WARMUP_INDEXES", "false").lower() == "true":
                from rag.index_cache import list_indexed
                from rag.retriever import get_index
                for st in list_indexed(INDEX_DIR):
                    t = time.time()
                    get_index(st["slug"])
                    _warm["steps"].append({"step": f"index {st['slug']}", "s": round(time.time() - t, 1)})
            _warm.update(state="done")
        except Exception as e:  # noqa: BLE001
            _warm.update(state="failed", detail=f"{type(e).__name__}: {e}")
        finally:
            _warm["finished"] = time.time()

    threading.Thread(target=run, name="warmup", daemon=True).start()


def _data_writable() -> tuple[bool, str]:
    try:
        probe = Path(DATA_DIR) / ".write_probe"
        probe.write_text(str(time.time()), encoding="utf-8")
        probe.unlink()
        return True, str(DATA_DIR)
    except OSError as e:
        return False, f"{DATA_DIR} is not writable: {e.strerror}"


def readiness() -> dict:
    """Each check: ok, required (failing a required check makes the pod not ready), detail."""
    from devops import faults, github_client
    from rag.index_cache import list_indexed
    from rag.llm import is_configured

    checks = {}
    ok, why = _data_writable()
    checks["data_volume"] = {"ok": ok, "required": True, "detail": why}

    ok, why = is_configured(LLM_PROVIDER)
    if faults.active("llm_auth"):
        ok, why = False, "API key rejected by provider (injected fault)"
    checks["llm"] = {"ok": ok, "required": True, "detail": f"{LLM_PROVIDER}:{LLM_MODEL} — {why}"}

    try:
        faults.check_vector_db()
        n = len(list_indexed(INDEX_DIR))
        checks["indexes"] = {"ok": True, "required": False, "detail": f"{n} repositories indexed"}
    except Exception as e:  # noqa: BLE001
        checks["indexes"] = {"ok": False, "required": True, "detail": f"vector store unavailable: {e}"}

    w = _warm["state"]
    checks["warmup"] = {"ok": w in ("done", "skipped"), "required": w == "running",
                        "detail": w + (f" — {_warm['detail']}" if _warm["detail"] else "")}
    if w == "failed":
        checks["warmup"]["required"] = True

    rl = github_client.rate.as_dict()
    gh_detail = "token set" if GITHUB_TOKEN else "no GITHUB_TOKEN (60 requests/hour)"
    if rl["remaining"] is not None:
        gh_detail += f", {rl['remaining']}" + (f"/{rl['limit']}" if rl["limit"] else "") + " requests left"
    if rl["low"] and rl["reset_epoch"]:
        gh_detail += " — adding repositories will fail until " + time.strftime("%H:%M", time.localtime(rl["reset_epoch"]))
    # only a nearly exhausted quota affects users right now; a missing token is shown as detail
    checks["github"] = {"ok": not rl["low"], "required": False, "detail": gh_detail, "rate_limit": rl}

    ready = all(c["ok"] for c in checks.values() if c["required"])
    degraded = any(not c["ok"] for c in checks.values())
    return {"ready": ready, "status": "ok" if not degraded else ("degraded" if ready else "not_ready"),
            "checks": checks, "uptime_s": round(time.time() - STARTED_AT), **VERSION}
