"""Background ingestion jobs (DEV-02).

Before: POST /api/ingest ran the whole ingestion inside the HTTP request. A real ingestion took
~23 minutes (ingestion.log: 1411 s) but nginx gives up after 300 s, so the user got a 504 Gateway
Timeout while ingestion kept running, clicked "Verify & Add" again, and started a second ingestion of
the same repository on top of the first one.

Now: POST /api/ingest returns 202 + a job id immediately; the UI polls GET /api/ingest/jobs/{id} for
stage, progress % and log tail. Only one job per repository can run at a time (409 otherwise).
Job state is written to DATA_DIR/jobs/*.json, so with several replicas on a shared volume any pod
can report progress.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from pathlib import Path

from config import BASE_DIR, DATA_DIR

JOBS_DIR = DATA_DIR / "jobs"
JOBS_DIR.mkdir(parents=True, exist_ok=True)
STALE_AFTER_S = int(os.getenv("INGEST_STALE_AFTER_S", str(3 * 3600)))

_lock = threading.Lock()
_running: dict[str, str] = {}  # slug -> job_id (this process)

# tqdm / ingestion log lines -> (stage label, progress range in %)
STAGES = [
    (re.compile(r"clon|pydriller|commits?:", re.I), "Cloning & reading commits", (2, 25)),
    (re.compile(r"issues?|pull|prs?:|review", re.I), "Fetching issues, PRs and reviews", (25, 50)),
    (re.compile(r"code chunks|extract|chunk", re.I), "Chunking source code", (50, 60)),
    (re.compile(r"embedding", re.I), "Embedding documents", (60, 97)),
    (re.compile(r"edges=|counts|\"code\":", re.I), "Writing index", (97, 99)),
]
PCT = re.compile(r"(\d{1,3})%\|")


def command(slug: str) -> list[str]:
    """The ingestion command. Tests replace this to run a short fake ingestion."""
    return [sys.executable, "-m", "ingestion.run_ingestion", "--repo", slug]


def _path(job_id: str) -> Path:
    return JOBS_DIR / f"{job_id}.json"


def _save(job: dict) -> None:
    tmp = _path(job["id"]).with_suffix(".tmp")
    tmp.write_text(json.dumps(job), encoding="utf-8")
    os.replace(tmp, _path(job["id"]))  # atomic: readers never see half a file


def get(job_id: str) -> dict | None:
    if not re.fullmatch(r"[0-9a-f]{12}", job_id or ""):
        return None
    p = _path(job_id)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def list_jobs(limit: int = 20) -> list[dict]:
    jobs = []
    for p in sorted(JOBS_DIR.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
        try:
            jobs.append(json.loads(p.read_text(encoding="utf-8")))
        except json.JSONDecodeError:
            continue
    return jobs


def active_job_for(slug: str) -> dict | None:
    """A queued/running job for this repo (from any replica sharing the volume), ignoring stale ones."""
    for job in list_jobs(limit=200):
        if job["slug"] == slug and job["status"] in ("queued", "running"):
            if time.time() - job.get("updated_at", 0) < STALE_AFTER_S:
                return job
    return None


def _progress_from(line: str, job: dict) -> None:
    for pattern, label, (lo, hi) in STAGES:
        if pattern.search(line):
            job["stage"] = label
            m = PCT.search(line)
            frac = int(m.group(1)) / 100 if m else 0
            job["progress"] = max(job.get("progress", 0), round(lo + (hi - lo) * frac))
            break


def _run(job: dict) -> None:
    tail: deque[str] = deque(maxlen=40)
    job.update(status="running", started_at=time.time(), stage="Starting", progress=1)
    _save(job)
    try:
        proc = subprocess.Popen(command(job["slug"]), cwd=str(BASE_DIR), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, bufsize=1)
        last_save = 0.0
        for raw in proc.stdout:  # tqdm uses \r; split so progress updates are seen
            for line in raw.replace("\r", "\n").splitlines():
                line = line.strip()
                if not line:
                    continue
                tail.append(line[:300])
                _progress_from(line, job)
                if time.time() - last_save > 1.0:
                    job.update(log_tail=list(tail), updated_at=time.time())
                    _save(job)
                    last_save = time.time()
        rc = proc.wait()
        job["log_tail"] = list(tail)
        if rc == 0:
            job.update(status="succeeded", stage="Done", progress=100)
        else:
            job.update(status="failed", stage="Failed", error=_explain_failure(list(tail), rc))
    except Exception as e:  # noqa: BLE001
        job.update(status="failed", stage="Failed", error=f"{type(e).__name__}: {e}")
    finally:
        job.update(finished_at=time.time(), updated_at=time.time())
        _save(job)
        with _lock:
            _running.pop(job["slug"], None)
        try:
            from rag.retriever import get_index
            get_index.cache_clear()
        except Exception:  # noqa: BLE001 - chromadb may be absent in light test envs
            pass


def _explain_failure(tail: list[str], rc: int) -> str:
    text = "\n".join(tail).lower()
    if "rate limit" in text or "403" in text:
        return "GitHub API rate limit or permission error while fetching history. Add/refresh GITHUB_TOKEN."
    if "repository not found" in text or "404" in text:
        return "Repository not found or private."
    if "no space left" in text:
        return "The data volume is full."
    if "killed" in text or rc in (-9, 137):
        return "Ingestion was killed (out of memory). Give the backend more memory."
    return f"Ingestion exited with code {rc}. See the log tail."


def start(slug: str, repo: str) -> tuple[dict, bool]:
    """Start a job; returns (job, created). created=False means one is already running for this repo."""
    with _lock:
        existing = active_job_for(slug)
        if existing:
            return existing, False
        job = {"id": uuid.uuid4().hex[:12], "slug": slug, "repo": repo, "status": "queued",
               "stage": "Queued", "progress": 0, "created_at": time.time(), "updated_at": time.time(),
               "log_tail": [], "error": None}
        _save(job)
        _running[slug] = job["id"]
    threading.Thread(target=_run, args=(job,), name=f"ingest-{slug}", daemon=True).start()
    return job, True
