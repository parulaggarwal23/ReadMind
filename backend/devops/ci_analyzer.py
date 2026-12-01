"""CI/CD failure analysis: why did the pipeline fail, from a developer's point of view.

Sources, in order:
  1. GitHub Actions (live) — the repository's recent workflow runs, failed jobs and the tail of their
     logs. Needs GITHUB_TOKEN with `actions:read` (a classic token with `repo` scope works) and
     CI_GITHUB_REPO (default parulaggarwal23/ReadMind).
  2. Local pipeline — devops/local_pipeline.py runs the same steps as ci.yml on this machine and saves
     data/devops/local_pipeline.json.

Each failure is classified by matching its log against known patterns (dependency resolution,
missing module, Python version, failing test, frontend build, Docker build, timeout, rate limit /
network, missing secret, syntax error) and gets an explanation and a concrete fix. A workflow that
fails and passes on the same commit is flagged as flaky.
"""
from __future__ import annotations

import io
import json
import os
import re
import time
import zipfile
from pathlib import Path

import requests

from config import DEVOPS_REPORTS_DIR, GITHUB_TOKEN

DEVOPS_DIR = DEVOPS_REPORTS_DIR
CI_REPO = os.getenv("CI_GITHUB_REPO", os.getenv("READMIND_GITHUB_REPO", "parulaggarwal23/ReadMind"))
CACHE_TTL = 300

RULES = [
    {"id": "dependency_resolution", "category": "Dependencies", "title": "Dependency versions cannot be resolved",
     "patterns": [r"ResolutionImpossible", r"Could not find a version that satisfies", r"No matching distribution",
                  r"npm ERR! code ERESOLVE", r"conflicting peer dependency", r"pip's dependency resolver"],
     "explain": "pip/npm could not find a set of versions that satisfies every requirement.",
     "fix": "Pin the conflicting package (see the log line), keep requirements.txt and requirements-ci.txt in sync "
            "(dependency doctor), and let Dependabot propose upgrades one at a time."},
    {"id": "python_version", "category": "Dependencies", "title": "Package not available for this Python version",
     "patterns": [r"requires-python", r"Requires-Python", r"is not supported on this platform",
                  r"Failed building wheel for", r"tree[-_]sitter[-_]languages", r"metadata-generation-failed"],
     "explain": "A package has no wheel for the runner's Python version (e.g. tree_sitter_languages / Qodo Cover "
                "on Python 3.13), so pip tries to build it from source and fails.",
     "fix": "Use the Python version the project supports (3.11 in Dockerfile and CI), or pin a version with wheels."},
    {"id": "missing_module", "category": "Dependencies", "title": "Module imported but not installed",
     "patterns": [r"ModuleNotFoundError: No module named '([^']+)'", r"ImportError: cannot import name",
                  r"Cannot find module '([^']+)'", r"Failed to resolve import \"([^\"]+)\""],
     "explain": "Code imports a package that the environment did not install — typically added to requirements.txt "
                "but not to requirements-ci.txt (or imported at module level when it should be lazy).",
     "fix": "Add the package to the requirements file CI installs, or import it lazily inside the function."},
    {"id": "test_failure", "category": "Tests", "title": "Unit tests failed",
     "patterns": [r"FAILED tests/\S+", r"=+ \d+ failed", r"AssertionError", r"\d+ failed, \d+ passed",
                  r"Error: expect\(", r"\d+ failed\s*$"],
     "explain": "One or more tests failed — the change broke expected behaviour (or a test is wrong).",
     "fix": "Open the DevOps Health → Tests view for the failing test, its message and the issue it covers; "
            "reproduce with `LLM_PROVIDER=mock EMBED_MODEL=hash pytest -q <test id>`."},
    {"id": "frontend_build", "category": "Build", "title": "Frontend build failed",
     "patterns": [r"error during build", r"\[vite\].*error", r"Transform failed", r"Unexpected token",
                  r"Expected .* but found", r"Build failed"],
     "explain": "Vite could not compile the React app (syntax error, bad import, missing file).",
     "fix": "Run `cd frontend && npm run build` locally; the first error in the log names the file and line."},
    {"id": "syntax_error", "category": "Build", "title": "Python syntax / compile error",
     "patterns": [r"SyntaxError:", r"IndentationError:", r"\*\*\* Error compiling"],
     "explain": "`python -m compileall` or an import hit invalid Python.",
     "fix": "Fix the file and line named in the error; enable a pre-commit check (ruff/pyflakes)."},
    {"id": "docker_build", "category": "Build", "title": "Docker image build failed",
     "patterns": [r"failed to solve", r"executor failed running", r"ERROR \[.*\] RUN", r"docker compose build.*error",
                  r"no space left on device"],
     "explain": "A Dockerfile step failed (package install, model download, missing file in the build context).",
     "fix": "Build locally with `docker compose build --progress=plain` to see the failing RUN step; check .dockerignore."},
    {"id": "timeout", "category": "Infrastructure", "title": "Job timed out",
     "patterns": [r"exceeded the maximum execution time", r"The operation was canceled", r"Timeout", r"timed out"],
     "explain": "The job ran longer than its limit (slow model download, hanging network call, waiting for input).",
     "fix": "Cache pip/npm/model downloads, add timeouts to network calls, and set timeout-minutes on the job."},
    {"id": "rate_limit_network", "category": "Infrastructure", "title": "Network / rate limit during CI",
     "patterns": [r"API rate limit exceeded", r"429 Too Many Requests", r"ECONNRESET", r"Could not resolve host",
                  r"Temporary failure in name resolution", r"Read timed out", r"403 Forbidden"],
     "explain": "A download or API call from the runner failed or was throttled (GitHub API, Hugging Face, PyPI).",
     "fix": "Re-run once; if it repeats, authenticate the call (GITHUB_TOKEN / HF_TOKEN) and cache downloads."},
    {"id": "missing_secret", "category": "Configuration", "title": "Secret or environment variable missing",
     "patterns": [r"GEMINI_API_KEY", r"Add a .*secret", r"secrets\.\w+ is empty", r"401 Unauthorized",
                  r"API key not valid", r"Bad credentials"],
     "explain": "The workflow needs a secret that is not set for this repository (or forks cannot read it).",
     "fix": "Add it under Settings → Secrets and variables → Actions; make the step skip cleanly when it is absent."},
]


def classify(log_text: str) -> dict:
    """Best matching rule for a log; the first matching line is returned as evidence."""
    lines = log_text.splitlines()
    best, best_score, evidence = None, 0, ""
    for rule in RULES:
        score, first = 0, ""
        for pat in rule["patterns"]:
            rx = re.compile(pat, re.M)
            for ln in lines:
                if rx.search(ln):
                    score += 1
                    first = first or ln.strip()
                    break
        if score > best_score:
            best, best_score, evidence = rule, score, first
    if not best:
        return {"id": "unknown", "category": "Unknown", "title": "Unclassified failure",
                "explain": "No known failure pattern matched.", "fix": "Read the log tail below.", "evidence": ""}
    out = {k: best[k] for k in ("id", "category", "title", "explain", "fix")}
    out["evidence"] = re.sub(r"^\S+Z\s", "", evidence)[:300]  # drop the GitHub timestamp prefix
    return out


# ---------------------------------------------------------------- GitHub Actions (live)
def _gh(path: str, raw: bool = False):
    h = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {GITHUB_TOKEN}"}
    r = requests.get(f"https://api.github.com{path}", headers=h, timeout=20, allow_redirects=True)
    r.raise_for_status()
    return r.content if raw else r.json()


def _job_log_tail(job_id: int, n: int = 150) -> str:
    try:
        content = _gh(f"/repos/{CI_REPO}/actions/jobs/{job_id}/logs", raw=True)
    except requests.RequestException:
        return ""
    if content[:2] == b"PK":  # some endpoints return a zip
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            content = b"\n".join(z.read(n_) for n_ in z.namelist())
    text = content.decode("utf-8", "replace")
    return "\n".join(text.splitlines()[-n:])


def fetch_github_runs(limit: int = 15) -> dict:
    runs = _gh(f"/repos/{CI_REPO}/actions/runs?per_page={limit}")["workflow_runs"]
    out = []
    outcome_by_sha: dict[tuple, set] = {}
    for run in runs:
        key = (run["name"], run["head_sha"])
        outcome_by_sha.setdefault(key, set()).add(run["conclusion"])
    for run in runs:
        item = {"id": run["id"], "workflow": run["name"], "status": run["status"], "conclusion": run["conclusion"],
                "branch": run["head_branch"], "sha": run["head_sha"][:7], "event": run["event"],
                "title": run.get("display_title", ""), "url": run["html_url"], "created_at": run["created_at"],
                "duration_s": None, "failures": [],
                "flaky": {"failure", "success"} <= outcome_by_sha.get((run["name"], run["head_sha"]), set())}
        try:
            t0 = time.mktime(time.strptime(run["run_started_at"], "%Y-%m-%dT%H:%M:%SZ"))
            t1 = time.mktime(time.strptime(run["updated_at"], "%Y-%m-%dT%H:%M:%SZ"))
            item["duration_s"] = int(t1 - t0)
        except (KeyError, TypeError, ValueError):
            pass
        if run["conclusion"] == "failure":
            jobs = _gh(f"/repos/{CI_REPO}/actions/runs/{run['id']}/jobs")["jobs"]
            for job in jobs:
                if job["conclusion"] != "failure":
                    continue
                step = next((s["name"] for s in job.get("steps", []) if s.get("conclusion") == "failure"), "")
                tail = _job_log_tail(job["id"])
                item["failures"].append({"job": job["name"], "step": step, "url": job["html_url"],
                                         "classification": classify(tail), "log_tail": tail[-4000:]})
        out.append(item)
    return {"source": "github_actions", "repo": CI_REPO, "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "runs": out}


# ---------------------------------------------------------------- summary
def _summarise(data: dict) -> dict:
    runs = data.get("runs", [])
    done = [r for r in runs if r.get("conclusion") in ("success", "failure")]
    failed = [r for r in done if r["conclusion"] == "failure"]
    cats: dict[str, int] = {}
    for r in failed:
        for f in r.get("failures", []):
            c = f["classification"]["title"]
            cats[c] = cats.get(c, 0) + 1
    data["summary"] = {
        "runs": len(runs), "failed": len(failed),
        "success_rate": round(100 * (len(done) - len(failed)) / len(done), 1) if done else None,
        "flaky": sum(1 for r in runs if r.get("flaky")),
        "by_category": dict(sorted(cats.items(), key=lambda kv: -kv[1])),
        "last": runs[0]["conclusion"] if runs else None,
    }
    return data


def pipeline_status(refresh: bool = False) -> dict:
    """Live GitHub Actions data when possible, otherwise the latest local pipeline run."""
    DEVOPS_DIR.mkdir(parents=True, exist_ok=True)
    cache = DEVOPS_DIR / "ci_github_cache.json"
    errors = []
    if GITHUB_TOKEN:
        if not refresh and cache.exists() and time.time() - cache.stat().st_mtime < CACHE_TTL:
            return json.loads(cache.read_text(encoding="utf-8"))
        try:
            data = _summarise(fetch_github_runs())
            cache.write_text(json.dumps(data), encoding="utf-8")
            return data
        except requests.HTTPError as e:
            code = e.response.status_code if e.response is not None else "?"
            errors.append(f"GitHub Actions API returned {code} for {CI_REPO} "
                          "(token needs actions:read / repo scope; check CI_GITHUB_REPO)")
        except requests.RequestException as e:
            errors.append(f"GitHub unreachable: {type(e).__name__}")
    else:
        errors.append("GITHUB_TOKEN not set — showing the local pipeline instead of GitHub Actions")

    local = DEVOPS_DIR / "local_pipeline.json"
    if local.exists():
        data = json.loads(local.read_text(encoding="utf-8"))
        data["notice"] = "; ".join(errors)
        return _summarise(data)
    return {"source": "none", "runs": [], "notice": "; ".join(errors) +
            ". Run the local pipeline (button above or `python -m devops.local_pipeline`).",
            "summary": {"runs": 0, "failed": 0, "success_rate": None, "flaky": 0, "by_category": {}, "last": None}}
