"""/api/devops/* — data for the DevOps Health tab.

GET  /api/devops/overview          scorecard: tests, issues fixed, pipeline, dependencies, readiness
GET  /api/devops/tests             every test case (backend API/infra + Playwright user journeys), grouped by issue
GET  /api/devops/issues            the issue catalog (devops/issues.yaml)
GET  /api/devops/pipeline          CI runs (GitHub Actions live, or the local pipeline) with failure analysis
POST /api/devops/run               run the pipeline locally now (tests + dependency doctor) in the background
GET  /api/devops/run               status of that run
GET  /api/devops/dependencies      dependency doctor findings
GET  /api/devops/faults            fault-injection switches;  POST to toggle, POST /faults/reset
GET  /api/devops/artifact?path=    a Playwright screenshot of a failed user journey

Running checks and toggling faults is allowed when DEVOPS_ALLOW_RUNS / DEVOPS_FAULTS_ENABLED are true
(default in dev and docker compose; false in k8s/configmap.yaml).
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from devops import ci_analyzer, dependency_doctor, faults, security_pipeline, test_report

router = APIRouter(prefix="/api/devops", tags=["devops"])
ALLOW_RUNS = os.getenv("DEVOPS_ALLOW_RUNS", "true").lower() == "true"

_run_state = {"running": False, "started_at": None, "finished_at": None, "result": None, "error": None}
_run_lock = threading.Lock()
_sec_state = {"running": False, "started_at": None, "finished_at": None, "result": None, "error": None}
_sec_lock = threading.Lock()


@router.get("/tests")
def tests():
    return test_report.build()


@router.get("/issues")
def issues():
    return test_report.load_issues()


@router.get("/pipeline")
def pipeline(refresh: bool = False):
    return ci_analyzer.pipeline_status(refresh=refresh)


@router.get("/dependencies")
def dependencies():
    return dependency_doctor.run()


@router.get("/run")
def run_status():
    return {**_run_state, "allowed": ALLOW_RUNS}


@router.post("/run", status_code=202)
def run_now(frontend: bool = False):
    if not ALLOW_RUNS:
        raise HTTPException(403, {"code": "RUNS_DISABLED", "message": "Running checks from the UI is disabled here.",
                                  "hint": "Set DEVOPS_ALLOW_RUNS=true (dev / docker compose) or use CI."})
    with _run_lock:
        if _run_state["running"]:
            return _run_state

        def work():
            from devops import local_pipeline
            try:
                _run_state["result"] = local_pipeline.run(frontend=frontend)
            except Exception as e:  # noqa: BLE001
                _run_state["error"] = f"{type(e).__name__}: {e}"
            finally:
                _run_state.update(running=False, finished_at=time.time())

        _run_state.update(running=True, started_at=time.time(), finished_at=None, result=None, error=None)
        threading.Thread(target=work, name="devops-run", daemon=True).start()
    return _run_state


class FaultToggle(BaseModel):
    name: str
    enabled: bool
    value: float | None = None


@router.get("/faults")
def get_faults():
    return {"enabled": faults.FAULTS_ENABLED, "faults": faults.list_faults()}


@router.post("/faults")
def toggle_fault(t: FaultToggle):
    if not faults.FAULTS_ENABLED:
        raise HTTPException(403, {"code": "FAULTS_DISABLED", "message": "Fault injection is disabled on this server.",
                                  "hint": "Set DEVOPS_FAULTS_ENABLED=true (never in production)."})
    try:
        faults.set_fault(t.name, t.enabled, t.value)
    except KeyError:
        raise HTTPException(404, {"code": "UNKNOWN_FAULT", "message": f"Unknown fault '{t.name}'."})
    return get_faults()


@router.post("/faults/reset")
def reset_faults():
    faults.reset()
    return get_faults()


@router.get("/artifact")
def artifact(path: str):
    root = test_report.DEVOPS_DATA.resolve()
    p = (root / path).resolve()
    if root not in p.parents or not p.is_file() or p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webm"):
        raise HTTPException(404, "artifact not found")
    return FileResponse(p)


@router.get("/security")
def security():
    return security_pipeline.load_or_run()


@router.get("/repo/{slug}")
def repo_health(slug: str, refresh: bool = False):
    """Repo-scoped DevOps & security health for whichever repository the user selected."""
    from devops import repo_analyzer
    try:
        return repo_analyzer.analyze(slug, refresh_github=refresh)
    except FileNotFoundError:
        raise HTTPException(404, {"code": "REPO_NOT_INDEXED", "message": f"Repository '{slug}' is not indexed yet."})


@router.post("/repo/{slug}/sanitize")
def sanitize_repo(slug: str):
    """Redact unmasked secrets & quarantine injection payloads in an indexed repo's docs.jsonl."""
    from api.guards import safe_slug
    from config import INDEX_DIR
    from devops import repo_analyzer
    from ingestion.sanitizer import sanitize_indexed_repo

    slug = safe_slug(slug)
    try:
        report = sanitize_indexed_repo(INDEX_DIR, slug)
        return {"sanitization_report": report, "repo_health": repo_analyzer.analyze(slug)}
    except FileNotFoundError:
        raise HTTPException(404, {"code": "REPO_NOT_INDEXED", "message": f"Repository '{slug}' is not indexed yet."})


@router.get("/security/run")
def security_run_status():
    return {**_sec_state, "allowed": ALLOW_RUNS}


@router.post("/security/run", status_code=202)
def security_run_now(tests: bool = False):
    if not ALLOW_RUNS:
        raise HTTPException(403, {"code": "RUNS_DISABLED", "message": "Running checks from the UI is disabled here.",
                                  "hint": "Set DEVOPS_ALLOW_RUNS=true (dev / docker compose) or use CI."})
    with _sec_lock:
        if _sec_state["running"]:
            return _sec_state

        def work():
            try:
                _sec_state["result"] = security_pipeline.run(run_tests=tests)
            except Exception as e:  # noqa: BLE001
                _sec_state["error"] = f"{type(e).__name__}: {e}"
            finally:
                _sec_state.update(running=False, finished_at=time.time())

        _sec_state.update(running=True, started_at=time.time(), finished_at=None, result=None, error=None)
        threading.Thread(target=work, name="devops-security-run", daemon=True).start()
    return _sec_state


@router.get("/overview")
def overview():
    from devops import runtime
    rep = test_report.build()
    try:
        pipe = ci_analyzer.pipeline_status()
    except Exception as e:  # noqa: BLE001
        pipe = {"source": "error", "summary": {}, "notice": str(e)}
    deps = dependency_doctor.run()
    sec = security_pipeline.load_or_run()
    issues = rep["issues"]
    sev_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    return {
        "tests": {"counts": rep["counts"], "baseline_counts": rep["baseline_counts"],
                  "suites": rep["suites"], "coverage_pct": (rep["coverage"] or {}).get("line_pct")},
        "issues": {"total": len(issues), "fixed": sum(i["status"] == "fixed" for i in issues),
                   "open": sum(i["status"] == "open" for i in issues),
                   "untested": sum(i["status"] == "untested" for i in issues),
                   "by_category": _count(issues, "category"),
                   "top_open": sorted([i for i in issues if i["status"] != "fixed"],
                                      key=lambda i: sev_rank.get(i["severity"], 9))[:5]},
        "pipeline": {"source": pipe.get("source"), "summary": pipe.get("summary", {}), "notice": pipe.get("notice")},
        "dependencies": {"counts": deps["counts"], "audit": deps["audit"]},
        "security": {"overall_status": sec.get("overall_status"), "totals": sec.get("totals", {})},
        "readiness": runtime.readiness(),
        "faults_active": [f["name"] for f in faults.list_faults() if f["enabled"]],
    }


def _count(items, key):
    out: dict[str, int] = {}
    for i in items:
        out[i[key]] = out.get(i[key], 0) + 1
    return out
