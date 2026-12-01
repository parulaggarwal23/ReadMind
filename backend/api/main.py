import json
import os
import shutil
import subprocess
from typing import Literal, Optional

import yaml
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from config import (
    BASE_DIR,
    CORS_ORIGINS,
    EVAL_DIR,
    GITHUB_TOKEN,
    INDEX_DIR,
    LLM_MODEL,
    LLM_PROVIDER,
    RAW_DIR,
    REPOS_DIR,
    REPOS_FILE,
)
from api import guards, ingest_jobs
from devops import faults, github_client, runtime
from devops.router import router as devops_router
from rag.index_cache import list_indexed as _list_indexed
from rag.llm import LLMError, is_configured, use_model
from rag.pipeline import CONDITIONS, ENGINES, answer_question
from api.sync_manager import check_repo_updates, dismiss_repo_update, simulate_github_push, sync_repo_updates
from api.k8s_manager import get_cluster_status, simulate_traffic_spike, reset_traffic, get_k8s_manifests
from api.sourcegraph_client import router as sourcegraph_router

app = FastAPI(title="ReadMind", version=runtime.VERSION["version"])
app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS, allow_methods=["*"], allow_headers=["*"])
app.include_router(sourcegraph_router)
app.include_router(devops_router)


def get_index(slug):
    """Lazy import so the API module loads without chromadb (light CI env)."""
    from rag.retriever import get_index as _get_index
    return _get_index(slug)


def _clear_index_cache():
    try:
        from rag.retriever import get_index as _get_index
        _get_index.cache_clear()
    except ImportError:
        pass


def list_indexed():
    return _list_indexed(INDEX_DIR)


@app.on_event("startup")
def _startup():
    runtime.warm_up()


@app.exception_handler(LLMError)
def _llm_error(_request: Request, e: LLMError):
    """DEV-06: provider failures become a stable, readable error instead of 'ClientError: 429 ...'."""
    headers = {"Retry-After": str(e.retry_after)} if e.retry_after else None
    return JSONResponse(status_code=e.status, content={"detail": e.detail()}, headers=headers)


# ---------- models the UI may pick (DEV-05) ----------
def _model_options() -> list[dict]:
    raw = os.getenv("LLM_MODEL_OPTIONS", "ollama:qwen2.5-coder:7b")
    seen, out = set(), []
    for item in [f"{LLM_PROVIDER}:{LLM_MODEL}"] + [x.strip() for x in raw.split(",") if x.strip()]:
        if ":" not in item or item in seen:
            continue
        seen.add(item)
        provider, model = item.split(":", 1)
        out.append({"id": item, "provider": provider, "model": model, "default": item == f"{LLM_PROVIDER}:{LLM_MODEL}"})
    return out


def _resolve_model(model_id: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    if not model_id:
        return None, None
    for m in _model_options():
        if m["id"] == model_id:
            return m["provider"], m["model"]
    raise HTTPException(400, {"code": "UNKNOWN_MODEL", "message": f"Model '{model_id}' is not enabled on this server.",
                              "hint": "Pick one from the model menu, or add it to LLM_MODEL_OPTIONS."})

Condition = Literal["llm_only", "code_only", "full_history"]
Engine = Literal["native", "langchain", "llamaindex"]


class AskRequest(BaseModel):
    repo: str
    question: str = Field(min_length=3, max_length=2000)
    condition: Condition = "full_history"
    top_k: int = Field(8, ge=1, le=20)
    engine: Engine = "native"  # native | langchain | llamaindex (same retrieval, prompts and LLM)
    model: Optional[str] = Field(None, description="'provider:model' from /api/models (DEV-05)")


class CompareRequest(BaseModel):
    repo: str
    question: str = Field(min_length=3, max_length=2000)
    top_k: int = Field(8, ge=1, le=20)
    engine: Engine = "native"
    model: Optional[str] = None


def _index(slug):
    guards.safe_slug(slug)
    try:
        return get_index(slug)
    except FileNotFoundError:
        raise HTTPException(404, {"code": "REPO_NOT_INDEXED",
                                  "message": f"Repository '{slug}' is not indexed yet.",
                                  "hint": "Add it in the Knowledge Base tab, or wait for its ingestion job to finish."})
    except (faults.InjectedFault, RuntimeError, ValueError, OSError) as e:
        # chromadb raises these when its files are locked, corrupt or on an unavailable volume
        raise HTTPException(503, {"code": "VECTOR_DB_UNAVAILABLE",
                                  "message": "The search index is unavailable right now.",
                                  "hint": "Check the data volume / ChromaDB pod; /api/health/ready shows details.",
                                  "provider_message": f"{type(e).__name__}: {e}"[:300]})


@app.get("/api/health")
def health():
    """Kept for the UI and old probes; `ready`/`checks` come from the real readiness check (DEV-08)."""
    r = runtime.readiness()
    return {"status": r["status"], "ready": r["ready"], "provider": LLM_PROVIDER, "model": LLM_MODEL,
            "git_sha": r["git_sha"], "checks": r["checks"]}


@app.get("/api/health/live")
def health_live():
    return {"status": "alive", "uptime_s": round(__import__("time").time() - runtime.STARTED_AT)}


@app.get("/api/health/ready")
def health_ready():
    r = runtime.readiness()
    return JSONResponse(status_code=200 if r["ready"] else 503, content=r)


@app.get("/api/version")
def version():
    return runtime.VERSION


@app.get("/api/models")
def models():
    out = []
    for m in _model_options():
        ok, why = is_configured(m["provider"])
        out.append({**m, "available": ok, "detail": why})
    return out


@app.get("/api/repos")
def repos():
    return list_indexed()


@app.get("/api/conditions")
def conditions():
    return [{"id": k, "label": v["label"]} for k, v in CONDITIONS.items()]


@app.get("/api/engines")
def engines():
    """RAG engines: ReadMind's native pipeline, or the same retrieval run through LangChain / LlamaIndex."""
    out = []
    for k, label in ENGINES.items():
        available = True
        if k == "langchain":
            available = _importable("langchain_core")
        elif k == "llamaindex":
            available = _importable("llama_index.core")
        out.append({"id": k, "label": label, "available": available})
    return out


def _importable(module):
    import importlib.util
    try:
        return importlib.util.find_spec(module) is not None
    except ModuleNotFoundError:
        return False


@app.post("/api/ask")
def ask(req: AskRequest):
    _index(req.repo)
    provider, model = _resolve_model(req.model)
    try:
        with use_model(provider, model):
            return answer_question(req.repo, req.question, req.condition, req.top_k, engine=req.engine)
    except (LLMError, HTTPException):
        raise
    except Exception as e:  # unexpected: still a readable, structured error
        raise HTTPException(502, {"code": "ANSWER_FAILED", "message": "Could not produce an answer.",
                                  "hint": "Try again; if it keeps failing check the backend logs.",
                                  "provider_message": f"{type(e).__name__}: {e}"[:300]})

@app.get("/api/repos/verify-github")
def verify_github_repo(repo: str = Query(...)):
    """Check a GitHub repository before ingesting it (DEV-03).

    Before: any GitHub answer other than 200/404 (403 rate limit, 401 bad token, 5xx) returned
    valid=True, so the user was told the repo was fine and ingestion failed ~20 minutes later."""
    owner_name = repo.strip().strip("/")
    if "github.com/" in owner_name:
        owner_name = owner_name.split("github.com/")[-1].strip("/")
    if owner_name.endswith(".git"):
        owner_name = owner_name[:-4]
    parts = [p for p in owner_name.split("/") if p]
    if len(parts) < 2:
        return {"valid": False, "code": "INVALID_REPO",
                "error": "Invalid format. Expected owner/repo (e.g. facebook/react)"}
    try:
        target = guards.safe_repo(f"{parts[0]}/{parts[1]}")
    except HTTPException as e:
        return {"valid": False, "code": "INVALID_REPO", "error": e.detail["message"]}
    slug = target.replace("/", "__")
    already = (INDEX_DIR / slug / "stats.json").exists()
    running = ingest_jobs.active_job_for(slug)

    r = github_client.get(f"/repos/{target}", ttl=30)
    if r.status == 200 and isinstance(r.data, dict):
        return {"valid": True, "repo": target, "slug": slug, "already_indexed": already,
                "ingesting_job": running["id"] if running else None,
                "description": r.data.get("description") or "", "stars": r.data.get("stargazers_count", 0),
                "is_private": r.data.get("private", False), "size_kb": r.data.get("size", 0),
                "verified_via": "github_api"}
    if r.error_code == "NOT_FOUND":
        return {"valid": False, "code": "NOT_FOUND",
                "error": f"Repository '{target}' was not found on GitHub (or it is private and the token cannot see it)."}
    if r.error_code == "GITHUB_DOWN":
        # GitHub API unreachable: git itself may still work. Say how it was verified.
        try:
            res = subprocess.run(["git", "ls-remote", "--exit-code", f"https://github.com/{target}.git", "HEAD"],
                                 capture_output=True, timeout=8)
            if res.returncode == 0:
                return {"valid": True, "repo": target, "slug": slug, "already_indexed": already,
                        "ingesting_job": running["id"] if running else None, "verified_via": "git",
                        "warning": "GitHub API is unreachable; verified with git. Issues/PRs may fail to download."}
        except Exception:
            pass
    return {"valid": False, "code": r.error_code or "GITHUB_ERROR", "error": r.message,
            "retry_after": r.retry_after_s}


@app.post("/api/ingest", status_code=202)
def run_ingest(req: dict):
    """Start ingestion as a background job (DEV-02) and return immediately with its id."""
    repo = guards.safe_repo(req.get("repo") or "")
    slug = repo.replace("/", "__")

    if REPOS_FILE.exists():
        cfg = yaml.safe_load(REPOS_FILE.read_text(encoding="utf-8")) or {}
        repo_entries = cfg.get("repos", [])
        if not any((r.get("github") if isinstance(r, dict) else r) == repo for r in repo_entries):
            repo_entries.append({"github": repo})
            cfg["repos"] = repo_entries
            tmp = REPOS_FILE.with_name(REPOS_FILE.name + ".tmp")
            tmp.write_text(yaml.dump(cfg, sort_keys=False), encoding="utf-8")
            os.replace(tmp, REPOS_FILE)

    job, created = ingest_jobs.start(slug, repo)
    if not created:
        return JSONResponse(status_code=409, content={"detail": {
            "code": "INGESTION_RUNNING", "message": f"{repo} is already being ingested ({job['progress']}%).",
            "hint": "Follow the existing job instead of starting another one.", "job": job}})
    return {"status": "queued", "slug": slug, "job": job}


@app.get("/api/ingest/jobs")
def ingest_jobs_list(limit: int = 20):
    return ingest_jobs.list_jobs(limit)


@app.get("/api/ingest/jobs/{job_id}")
def ingest_job(job_id: str):
    job = ingest_jobs.get(job_id)
    if not job:
        raise HTTPException(404, {"code": "JOB_NOT_FOUND", "message": "Ingestion job not found."})
    return job


@app.delete("/api/repos/{slug}")
def delete_repo(slug: str):
    """DEV-01: the slug comes from the URL; validate it and keep every path inside its data dir.
    `DELETE /api/repos/%2E%2E` used to remove DATA_DIR itself (all repositories)."""
    index_path = guards.child_path(INDEX_DIR, slug)
    raw_path = guards.child_path(RAW_DIR, slug)
    clone_path = guards.child_path(REPOS_DIR, slug)
    if not index_path.exists() and not raw_path.exists():
        raise HTTPException(404, {"code": "REPO_NOT_INDEXED", "message": f"Repository '{slug}' is not in the Knowledge Base."})
    if ingest_jobs.active_job_for(slug):
        raise HTTPException(409, {"code": "INGESTION_RUNNING", "message": "Wait for the running ingestion to finish."})
    repo = slug.replace("__", "/")
    
    # 1. Remove from repos.yaml
    if REPOS_FILE.exists():
        cfg = yaml.safe_load(REPOS_FILE.read_text(encoding="utf-8")) or {}
        repo_entries = cfg.get("repos", [])
        cfg["repos"] = [r for r in repo_entries if (r.get("github") if isinstance(r, dict) else r) != repo]
        REPOS_FILE.write_text(yaml.dump(cfg, sort_keys=False), encoding="utf-8")
        
    # 2. Delete index and raw data folders
    shutil.rmtree(index_path, ignore_errors=True)
    shutil.rmtree(raw_path, ignore_errors=True)
    shutil.rmtree(clone_path, ignore_errors=True)
    _clear_index_cache()
    
    return {"status": "deleted"}


@app.get("/api/repos/{slug}/check-updates")
def check_updates(slug: str):
    """Poll or check if repository has new commits / PRs on GitHub."""
    guards.safe_slug(slug)
    return check_repo_updates(slug)


@app.post("/api/repos/{slug}/dismiss-update")
def dismiss_update(slug: str):
    """Dismiss pending update notification for this repository."""
    guards.safe_slug(slug)
    return dismiss_repo_update(slug)


@app.post("/api/repos/{slug}/simulate-push")
def simulate_push(slug: str, req: dict = None):
    """Simulate a team member pushing new code to GitHub for live notification demonstration."""
    guards.safe_slug(slug)
    message = req.get("message") if req else None
    author = req.get("author", "Parul Aggarwal") if req else "Parul Aggarwal"
    return simulate_github_push(slug, message=message, author=author)


@app.post("/api/repos/{slug}/sync")
def sync_repo(slug: str):
    """Synchronize latest changes into the Knowledge Base, update stats, and re-index."""
    guards.safe_slug(slug)
    return sync_repo_updates(slug)


@app.post("/api/webhook/github")
async def github_webhook(request: Request, x_hub_signature_256: Optional[str] = Header(None),
                         x_github_event: Optional[str] = Header(None)):
    """GitHub Push / PR Webhook receiver for real-time continuous ingestion.
    DEV-04: requests must be signed with GITHUB_WEBHOOK_SECRET (X-Hub-Signature-256)."""
    body = await request.body()
    guards.verify_github_signature(body, x_hub_signature_256)
    if x_github_event == "ping":
        return {"status": "pong"}
    try:
        payload = json.loads(body or b"{}")
    except ValueError:
        raise HTTPException(400, {"code": "BAD_PAYLOAD", "message": "Webhook body is not JSON."})
    if x_github_event not in (None, "push"):
        return {"status": "ignored", "event": x_github_event}
    repo_info = payload.get("repository", {})
    repo_full = repo_info.get("full_name", "")
    if repo_full:
        slug = repo_full.replace("/", "__")
        head_commit = payload.get("head_commit", {})
        simulate_github_push(
            slug=slug,
            message=head_commit.get("message", "GitHub Push Event"),
            author=head_commit.get("author", {}).get("name", "GitHub Webhook")
        )
    return {"status": "received"}


@app.get("/api/k8s/status")
def k8s_status():
    """Return live Kubernetes cluster topology, microservices, and HPA auto-scaler state."""
    return get_cluster_status()


@app.post("/api/k8s/simulate-load")
def k8s_simulate_load():
    """Simulate high query traffic spike that triggers HPA auto-scaling."""
    return simulate_traffic_spike()


@app.post("/api/k8s/reset-load")
def k8s_reset_load():
    """Reset cluster traffic back to baseline."""
    return reset_traffic()


@app.get("/api/k8s/manifests")
def k8s_manifests():
    """Return raw Kubernetes declarative YAML manifests."""
    return get_k8s_manifests()


@app.get("/api/repos/{slug}/sample-chunks")
def sample_chunks(slug: str, skip: int = 0, limit: int = 10, type: str = None):
    idx = _index(slug)
    matching_ids = idx.get_typed_ids(type)
    total_matching = len(matching_ids)
    items = [idx.docs[i] for i in matching_ids[skip : skip + limit]]
    return {
        "items": items,
        "total": total_matching,
        "skip": skip,
        "limit": limit
    }


@app.get("/api/repos/{slug}/sample-embeddings")
def sample_embeddings(slug: str, skip: int = 0, limit: int = 10):
    idx = _index(slug)
    total_count = idx.collection.count()
    res = idx.collection.get(limit=limit, offset=skip, include=["embeddings", "metadatas"])
    samples = []
    if res and res.get("embeddings") is not None:
        for i in range(len(res["ids"])):
            emb = res["embeddings"][i]
            if hasattr(emb, "tolist"):
                emb = emb.tolist()
            truncated_emb = emb[:10] + [f"... ({len(emb) - 10} more dimensions omitted)"]
            samples.append({
                "id": res["ids"][i],
                "type": res["metadatas"][i]["type"] if res.get("metadatas") else "unknown",
                "embedding": truncated_emb
            })
    return {
        "items": samples,
        "total": total_count,
        "skip": skip,
        "limit": limit
    }

@app.post("/api/compare")
def compare(req: CompareRequest):
    _index(req.repo)
    provider, model = _resolve_model(req.model)
    results = []
    with use_model(provider, model):
        for cond in CONDITIONS:  # sequential so latency numbers aren't distorted
            try:
                results.append(answer_question(req.repo, req.question, cond, req.top_k, engine=req.engine))
            except LLMError as e:
                results.append({"condition": cond, "condition_label": CONDITIONS[cond]["label"],
                                "error": str(e), "error_detail": e.detail()})
                if e.code in ("LLM_QUOTA", "LLM_AUTH", "LLM_NOT_CONFIGURED"):
                    # the next conditions would fail the same way and burn more quota: stop here
                    for rest in list(CONDITIONS)[len(results):]:
                        results.append({"condition": rest, "condition_label": CONDITIONS[rest]["label"],
                                        "error": "Skipped: " + str(e), "error_detail": {**e.detail(), "skipped": True}})
                    break
            except Exception as e:
                results.append({"condition": cond, "condition_label": CONDITIONS[cond]["label"],
                                "error": f"{type(e).__name__}: {e}"})
    return results


@app.get("/api/evidence")
def evidence(repo: str, id: str = Query(..., min_length=3)):
    idx = _index(repo)
    doc_id = idx.resolve_id(id)
    if not doc_id:
        raise HTTPException(404, f"Evidence '{id}' not found")
    d = idx.docs[doc_id]
    linked = [{"id": n, "type": idx.docs[n]["type"], "title": idx.docs[n].get("title", ""),
               "date": idx.docs[n].get("date", "")} for n in idx.neighbours(doc_id)]
    return {"doc": d, "linked": linked}


def _read_json(name):
    p = EVAL_DIR / name
    if not p.exists():
        raise HTTPException(404, f"{name} not found. Run the evaluation first (see README).")
    return json.loads(p.read_text(encoding="utf-8"))


@app.get("/api/eval/summary")
def eval_summary():
    summary = _read_json("summary.json")
    
    # Map friend's custom keys to standard UI keys if needed
    if "n_questions" not in summary:
        summary["n_questions"] = max([c.get("n", 0) for c in summary.get("conditions", {}).values()] + [0])
        
    for c_id, c_data in summary.get("conditions", {}).items():
        if "mean" in c_data and "accuracy" not in c_data:
            c_data["accuracy"] = c_data["mean"]
    
    # Merge lexical_summary.json if it exists
    lex_path = EVAL_DIR / "lexical_summary.json"
    if lex_path.exists():
        lex = json.loads(lex_path.read_text(encoding="utf-8"))
        if "models" in lex and lex["models"]:
            model_key = list(lex["models"].keys())[0]
            lex_conds = lex["models"][model_key].get("conditions", {})
            for c_id, c_data in lex_conds.items():
                if c_id in summary.get("conditions", {}):
                    summary["conditions"][c_id]["token_f1"] = c_data.get("token_f1")
                    summary["conditions"][c_id]["ref_recall"] = c_data.get("ref_recall")
                    summary["conditions"][c_id]["key_points"] = c_data.get("key_points")
                    
    return summary


@app.get("/api/eval/results")
def eval_results(limit: int = 500):
    p = EVAL_DIR / "results.jsonl"
    if not p.exists():
        raise HTTPException(404, "results.jsonl not found. Run the evaluation first.")
    rows = [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
    return rows[:limit]
