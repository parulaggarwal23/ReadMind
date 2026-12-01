"""Per-repository DevOps, CI/CD, Dependency, and Security analyzer.

Analyzes any GitHub repository added to ReadMind using its local clone
(data/repos/<slug>), its indexed knowledge base (data/index/<slug>),
and live GitHub Actions runs when GITHUB_TOKEN is available.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx
import yaml

from api.guards import child_path, safe_slug
from config import GITHUB_TOKEN, INDEX_DIR, REPOS_DIR
from ingestion.sanitizer import SECRET_PATTERNS, audit_single_repo

_GH_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
CACHE_TTL_S = 120.0
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "dist", "build", "__pycache__", "target"}


def _fetch_gh_actions(github_slug: str, refresh: bool = False) -> dict[str, Any]:
    now = time.time()
    if not refresh and github_slug in _GH_CACHE:
        ts, cached = _GH_CACHE[github_slug]
        if now - ts < CACHE_TTL_S:
            return cached

    headers = {"Accept": "application/vnd.github+json", "User-Agent": "ReadMind-DevOps"}
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"

    out: dict[str, Any] = {"source": "github_actions", "runs": [], "summary": {}, "notice": None}
    try:
        r = httpx.get(
            f"https://api.github.com/repos/{github_slug}/actions/runs?per_page=15",
            headers=headers,
            timeout=6.0,
        )
        if r.status_code == 200:
            raw_runs = r.json().get("workflow_runs") or []
            runs = []
            for wr in raw_runs:
                runs.append({
                    "id": wr.get("id"),
                    "name": wr.get("name"),
                    "status": wr.get("status"),
                    "conclusion": wr.get("conclusion"),
                    "branch": wr.get("head_branch"),
                    "event": wr.get("event"),
                    "sha": (wr.get("head_sha") or "")[:7],
                    "created_at": wr.get("created_at"),
                    "url": wr.get("html_url"),
                })
            completed = [x for x in runs if x["status"] == "completed"]
            passed = sum(1 for x in completed if x["conclusion"] == "success")
            failed = sum(1 for x in completed if x["conclusion"] in {"failure", "timed_out"})
            rate = round((passed / len(completed)) * 100, 1) if completed else None
            out["runs"] = runs
            out["summary"] = {
                "runs": len(completed),
                "passed": passed,
                "failed": failed,
                "success_rate": rate,
                "last": completed[0]["conclusion"] if completed else None,
            }
        elif r.status_code in (401, 403):
            out["notice"] = f"GitHub API returned {r.status_code} (rate-limited or token missing)."
        else:
            out["notice"] = f"GitHub Actions API returned HTTP {r.status_code}."
    except Exception as e:  # noqa: BLE001
        out["notice"] = f"Could not reach GitHub Actions API: {type(e).__name__}"

    _GH_CACHE[github_slug] = (now, out)
    return out


def _scan_workflows(repo_dir: Path) -> list[dict[str, Any]]:
    wf_dir = repo_dir / ".github" / "workflows"
    if not wf_dir.is_dir():
        return []
    workflows = []
    for p in sorted(list(wf_dir.glob("*.yml")) + list(wf_dir.glob("*.yaml"))):
        try:
            data = yaml.safe_load(p.read_text(encoding="utf-8", errors="ignore")) or {}
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        triggers = data.get("on") or data.get(True) or {}
        if isinstance(triggers, dict):
            trig_list = list(triggers.keys())
        elif isinstance(triggers, list):
            trig_list = [str(t) for t in triggers]
        else:
            trig_list = [str(triggers)] if triggers else []
        jobs = list((data.get("jobs") or {}).keys())
        workflows.append({
            "file": p.name,
            "name": data.get("name") or p.stem,
            "triggers": trig_list[:5],
            "jobs": jobs,
        })
    return workflows


def _scan_dependencies(repo_dir: Path) -> dict[str, Any]:
    findings: list[dict[str, Any]] = []
    manifests: list[str] = []
    total_packages = 0

    for req in sorted(repo_dir.glob("**/requirements*.txt"))[:6]:
        if any(part in SKIP_DIRS for part in req.parts):
            continue
        rel = str(req.relative_to(repo_dir))
        manifests.append(rel)
        for line in req.read_text(encoding="utf-8", errors="ignore").splitlines():
            clean = line.split("#", 1)[0].strip()
            if not clean or clean.startswith(("-", "git+", "http")):
                continue
            total_packages += 1
            if "==" not in clean and "<" not in clean:
                pkg = re.split(r"[>=!~;\[]", clean)[0].strip()
                findings.append({
                    "level": "warning",
                    "ecosystem": "python",
                    "file": rel,
                    "package": pkg,
                    "title": f"Unpinned Python dependency: {clean}",
                    "fix": f"Pin an upper bound or exact version in {rel}.",
                })

    for pj in sorted(repo_dir.glob("**/package.json"))[:6]:
        if any(part in SKIP_DIRS for part in pj.parts):
            continue
        rel = str(pj.relative_to(repo_dir))
        manifests.append(rel)
        try:
            data = json.loads(pj.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            continue
        deps = {**(data.get("dependencies") or {}), **(data.get("devDependencies") or {})}
        total_packages += len(deps)
        for pkg, ver in deps.items():
            v = str(ver).strip()
            if v in {"*", "latest"} or v.startswith(">="):
                findings.append({
                    "level": "warning",
                    "ecosystem": "npm",
                    "file": rel,
                    "package": pkg,
                    "title": f"Loose npm version '{v}' for {pkg}",
                    "fix": f"Pin {pkg} with ^ or exact version in {rel}.",
                })
        has_lock = any(
            (d / lf).is_file()
            for d in (pj.parent, repo_dir)
            for lf in ("package-lock.json", "yarn.lock", "pnpm-lock.yaml")
        )
        if not has_lock:
            findings.append({
                "level": "error",
                "ecosystem": "npm",
                "file": rel,
                "package": "lockfile",
                "title": f"Missing JS lockfile next to {rel}",
                "fix": "Commit package-lock.json / yarn.lock / pnpm-lock.yaml for reproducible builds.",
            })

    for extra in ("pyproject.toml", "Cargo.toml", "go.mod", "CMakeLists.txt"):
        if (repo_dir / extra).is_file():
            manifests.append(extra)

    errors = sum(1 for f in findings if f["level"] == "error")
    warnings = sum(1 for f in findings if f["level"] == "warning")
    return {
        "manifests": manifests,
        "total_packages": total_packages,
        "counts": {"error": errors, "warning": warnings},
        "findings": findings[:40],
    }


def _snippet_around(lines: list[str], line_no: int, radius: int = 2) -> list[dict[str, Any]]:
    """Return a small code window around 1-based line_no, masking secret-like tokens."""
    start = max(1, line_no - radius)
    end = min(len(lines), line_no + radius)
    out = []
    for n in range(start, end + 1):
        txt = lines[n - 1]
        for pat, _ in SECRET_PATTERNS:
            txt = pat.sub(lambda m: m.group(0)[:6] + "****" + m.group(0)[-4:], txt)
        out.append({"line": n, "text": txt[:200], "match": n == line_no})
    return out


def _scan_repo_security(repo_dir: Path, audit: dict[str, Any]) -> dict[str, Any]:
    findings: list[dict[str, Any]] = []
    files_scanned = 0
    max_files = 250

    for root, dirs, files in os.walk(repo_dir):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            p = Path(root) / name
            rel = str(p.relative_to(repo_dir))
            if name.startswith("Dockerfile"):
                txt = p.read_text(encoding="utf-8", errors="ignore")
                lines = txt.splitlines()
                m_latest = re.search(r"^\s*FROM\s+\S+:latest\b", txt, re.M)
                if m_latest:
                    ln = txt[:m_latest.start()].count("\n") + 1
                    findings.append({
                        "severity": "HIGH",
                        "category": "container",
                        "title": f"Unpinned ':latest' base image in {rel}",
                        "location": rel,
                        "line": ln,
                        "snippet": _snippet_around(lines, ln),
                        "fix": "Pin an explicit base image version tag.",
                    })
                if not re.search(r"^\s*USER\s+(?!root\b)\S+", txt, re.M):
                    ln = next((i + 1 for i, l in enumerate(lines) if l.strip().startswith(("CMD", "ENTRYPOINT"))), len(lines) or 1)
                    findings.append({
                        "severity": "MEDIUM",
                        "category": "container",
                        "title": f"Container runs as root in {rel}",
                        "location": rel,
                        "line": ln,
                        "snippet": _snippet_around(lines, ln),
                        "fix": "Add a non-root USER instruction.",
                    })
            if p.suffix in {".py", ".js", ".ts", ".yml", ".yaml", ".env", ".json"} and files_scanned < max_files:
                files_scanned += 1
                if p.stat().st_size > 200_000:
                    continue
                txt = p.read_text(encoding="utf-8", errors="ignore")
                lines = txt.splitlines()
                for idx, line_txt in enumerate(lines, 1):
                    matched = False
                    for pat, label in SECRET_PATTERNS:
                        if pat.search(line_txt):
                            findings.append({
                                "severity": "CRITICAL",
                                "category": "secret",
                                "title": f"Potential {label} in {rel}",
                                "location": rel,
                                "line": idx,
                                "snippet": _snippet_around(lines, idx),
                                "fix": "Remove hardcoded credential and rotate token.",
                            })
                            matched = True
                            break
                    if matched:
                        break

    if audit.get("unredacted", 0) > 0:
        samples = audit.get("unredacted_samples") or []
        snippet = [
            {"line": i + 1, "text": f"[{s['type']}] {s['id']} — {', '.join(s['labels'])}", "match": True}
            for i, s in enumerate(samples)
        ]
        findings.append({
            "severity": "HIGH",
            "category": "kb-secret",
            "title": f"{audit['unredacted']} unredacted secret(s) in vector index",
            "location": "docs.jsonl",
            "line": 1,
            "snippet": snippet,
            "fix": "Re-index this repository with ingestion sanitizer enabled.",
        })

    sev_order = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}
    findings.sort(key=lambda f: sev_order.get(f["severity"], 9))
    blocking = sum(1 for f in findings if f["severity"] in {"CRITICAL", "HIGH"})
    warnings = sum(1 for f in findings if f["severity"] not in {"CRITICAL", "HIGH"})
    return {
        "status": "BLOCKED" if blocking else ("WARN" if findings else "PASSED"),
        "files_scanned": files_scanned,
        "blocking_count": blocking,
        "warning_count": warnings,
        "findings": findings[:25],
    }


def analyze(slug: str, refresh_github: bool = False) -> dict[str, Any]:
    slug = safe_slug(slug)
    idx_dir = child_path(INDEX_DIR, slug)
    repo_dir = child_path(REPOS_DIR, slug)
    stats_file = idx_dir / "stats.json"
    if not stats_file.is_file():
        raise FileNotFoundError(slug)

    stats = json.loads(stats_file.read_text(encoding="utf-8"))
    github_slug = stats.get("github", slug.replace("__", "/"))
    audit = audit_single_repo(INDEX_DIR, slug)
    clone_exists = repo_dir.is_dir()

    workflows = _scan_workflows(repo_dir) if clone_exists else []
    deps = _scan_dependencies(repo_dir) if clone_exists else {"manifests": [], "total_packages": 0, "counts": {"error": 0, "warning": 0}, "findings": []}
    security = _scan_repo_security(repo_dir, audit) if clone_exists else {"status": "PASSED" if audit.get("unredacted", 0) == 0 else "BLOCKED", "files_scanned": 0, "blocking_count": 0, "findings": []}
    gh_actions = _fetch_gh_actions(github_slug, refresh=refresh_github)

    devops_files = []
    if clone_exists:
        for rel in (".github/workflows", "Dockerfile", "docker-compose.yml", "requirements.txt", "package.json", "pyproject.toml", "CMakeLists.txt"):
            if (repo_dir / rel).exists():
                devops_files.append(rel)

    return {
        "slug": slug,
        "github": github_slug,
        "indexed_at": stats.get("indexed_at"),
        "counts": stats.get("counts", {}),
        "total_docs": stats.get("total", 0),
        "graph_nodes": stats.get("graph_nodes", 0),
        "graph_edges": stats.get("graph_edges", 0),
        "clone_present": clone_exists,
        "repo_devops_files": devops_files,
        "sanitization": audit,
        "workflows": workflows,
        "github_actions": gh_actions,
        "dependencies": deps,
        "security": security,
    }

