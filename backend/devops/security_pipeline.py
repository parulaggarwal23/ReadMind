"""4-Stage CI/CD Vulnerability & Security Pipeline for ReadMind.

    python -m devops.security_pipeline           # run Stages 1-4, write data/devops/security_report.json
    python -m devops.security_pipeline --strict  # exit 1 if any stage is BLOCKED

Stages:
  1. Code & Secret Gate       (leaked secrets + Python SAST)
  2. Dependency & Container   (pip-audit / npm audit + Dockerfile / K8s security + waiver policy)
  3. ReadMind AI & Knowledge  (Vector DB secret/injection audit + adversarial security tests)
  4. Build & SBOM Gate        (CycloneDX SBOM generation; blocked if Stages 1-3 fail)
"""
from __future__ import annotations

import argparse
import ast
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path
from typing import Any

import yaml

from config import DEVOPS_REPORTS_DIR, INDEX_DIR
from ingestion.sanitizer import SECRET_PATTERNS, audit_indexed_repos

BACKEND = Path(__file__).resolve().parent.parent
ROOT = BACKEND.parent
OUT = DEVOPS_REPORTS_DIR
POLICY_PATH = ROOT / "security-policy.yaml"

SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", "dist", "data"}
SCAN_EXTS = {".py", ".js", ".jsx", ".ts", ".tsx", ".yml", ".yaml", ".json", ".env"}


def load_policy() -> dict[str, Any]:
    if not POLICY_PATH.is_file():
        return {"gate": {"block_severities": ["CRITICAL", "HIGH"]}, "secret_allowlist_paths": [], "waivers": []}
    return yaml.safe_load(POLICY_PATH.read_text(encoding="utf-8")) or {}


def _active_waivers(policy: dict[str, Any]) -> tuple[dict[str, dict], list[dict]]:
    """Return (active_by_id, expired_list) based on today's UTC date."""
    today = dt.date.today().isoformat()
    active, expired = {}, []
    for w in policy.get("waivers") or []:
        wid = str(w.get("id", "")).strip()
        exp = str(w.get("expires_at", "")).strip()
        if not wid:
            continue
        if exp and exp < today:
            expired.append(w)
        else:
            active[wid] = w
    return active, expired


def _finding(severity: str, category: str, title: str, location: str, detail: str, fix: str,
             finding_id: str = "", waived: bool = False) -> dict[str, Any]:
    return {
        "id": finding_id or f"{category}:{title[:32]}",
        "severity": severity.upper(),
        "category": category,
        "title": title,
        "location": location,
        "detail": detail,
        "fix": fix,
        "waived": waived,
    }


def _scan_secrets(policy: dict[str, Any]) -> list[dict[str, Any]]:
    allow_prefixes = tuple(policy.get("secret_allowlist_paths") or [])
    findings: list[dict[str, Any]] = []
    for base in (BACKEND, ROOT / "frontend" / "src", ROOT / ".github", ROOT / "k8s"):
        if not base.exists():
            continue
        for root, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for name in files:
                p = Path(root) / name
                rel = str(p.relative_to(ROOT)).replace("\\", "/")
                if name == ".env" or p.suffix not in SCAN_EXTS:
                    continue
                if any(rel.startswith(pref) for pref in allow_prefixes):
                    continue
                try:
                    lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
                except OSError:
                    continue
                for idx, line in enumerate(lines, 1):
                    if "allow-secret" in line or "nosec" in line:
                        continue
                    for pat, label in SECRET_PATTERNS:
                        if pat.search(line):
                            findings.append(_finding(
                                "CRITICAL", "secret", f"Leaked {label}",
                                f"{rel}:{idx}", f"Matched secret pattern ({label}) in tracked source.",
                                "Remove the secret, rotate the key, and load it from .env / secret manager.",
                                finding_id=f"SECRET-{label}-{rel}:{idx}",
                            ))
    return findings


def _scan_sast() -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for root, dirs, files in os.walk(BACKEND):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if not name.endswith(".py"):
                continue
            p = Path(root) / name
            rel = str(p.relative_to(ROOT)).replace("\\", "/")
            if rel.startswith("backend/tests/"):
                continue
            try:
                src = p.read_text(encoding="utf-8", errors="ignore")
                tree = ast.parse(src, filename=rel)
            except (OSError, SyntaxError):
                continue
            lines = src.splitlines()
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    fn = ""
                    if isinstance(node.func, ast.Name):
                        fn = node.func.id
                    elif isinstance(node.func, ast.Attribute):
                        fn = node.func.attr
                    line_txt = lines[node.lineno - 1] if node.lineno <= len(lines) else ""
                    if "nosec" in line_txt:
                        continue
                    if fn in {"eval", "exec"}:
                        findings.append(_finding(
                            "HIGH", "sast", f"Unsafe dynamic execution ({fn})",
                            f"{rel}:{node.lineno}", f"Use of {fn}() allows arbitrary code execution.",
                            f"Replace {fn}() with safe parsing (e.g. ast.literal_eval or json.loads).",
                            finding_id=f"SAST-{fn.upper()}-{rel}:{node.lineno}",
                        ))
                    for kw in node.keywords:
                        if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                            findings.append(_finding(
                                "HIGH", "sast", "subprocess called with shell=True",
                                f"{rel}:{node.lineno}", "shell=True exposes command-injection risk.",
                                "Pass an argument list with shell=False.",
                                finding_id=f"SAST-SHELL-{rel}:{node.lineno}",
                            ))
                    if fn == "load" and isinstance(node.func, ast.Attribute):
                        if isinstance(node.func.value, ast.Name) and node.func.value.id == "yaml":
                            has_safe = any(
                                kw.arg == "Loader" and isinstance(kw.value, ast.Attribute) and "Safe" in kw.value.attr
                                for kw in node.keywords
                            )
                            if not has_safe:
                                findings.append(_finding(
                                    "HIGH", "sast", "Unsafe yaml.load() without SafeLoader",
                                    f"{rel}:{node.lineno}", "yaml.load() can execute arbitrary Python objects.",
                                    "Use yaml.safe_load() instead.",
                                    finding_id=f"SAST-YAML-{rel}:{node.lineno}",
                                ))
    return findings


def _scan_git_history(policy: dict[str, Any], max_commits: int = 15) -> list[dict[str, Any]]:
    """Scan recent git commits for secrets that may have been added and later deleted."""
    if not (ROOT / ".git").exists() or not shutil.which("git"):
        return []
    allow_prefixes = tuple(policy.get("secret_allowlist_paths") or [])
    findings: list[dict[str, Any]] = []
    try:
        p = subprocess.run(
            ["git", "log", f"-n{max_commits}", "-p", "--unified=0"],
            cwd=ROOT, capture_output=True, text=True, timeout=15,
        )
    except Exception:
        return []

    cur_commit, cur_file = "", ""
    seen: set[str] = set()
    for line in p.stdout.splitlines():
        if line.startswith("commit "):
            cur_commit = line.split()[1][:8]
        elif line.startswith("+++ b/"):
            cur_file = line[6:]
        elif line.startswith("+") and not line.startswith("+++"):
            if any(cur_file.startswith(pref) for pref in allow_prefixes):
                continue
            if "allow-secret" in line or "nosec" in line:
                continue
            for pat, label in SECRET_PATTERNS:
                if pat.search(line):
                    fid = f"GIT-SECRET-{label}-{cur_commit}-{cur_file}"
                    if fid not in seen:
                        seen.add(fid)
                        findings.append(_finding(
                            "CRITICAL", "git-secret", f"Secret ({label}) in git commit {cur_commit}",
                            f"{cur_file}@{cur_commit}",
                            f"Added secret pattern ({label}) found in git commit history.",
                            "Rotate the exposed credential and purge it from git history (git filter-repo).",
                            finding_id=fid,
                        ))
    return findings


def run_stage_1(policy: dict[str, Any]) -> dict[str, Any]:
    """Stage 1: Code & Secret Gate."""
    findings = _scan_secrets(policy) + _scan_git_history(policy) + _scan_sast()
    block_sevs = set(policy.get("gate", {}).get("block_severities") or ["CRITICAL", "HIGH"])
    blocked = any(f["severity"] in block_sevs and not f["waived"] for f in findings)
    return {
        "stage": 1,
        "name": "Code & Secret Gate",
        "status": "BLOCKED" if blocked else "PASSED",
        "summary": f"{len(findings)} finding(s) across source, git history & SAST",
        "findings": findings,
    }


def _scan_npm_audit(active_waivers: dict[str, dict]) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    audit_path = OUT / "npm_audit.json"
    data = None
    if shutil.which("npm") and (ROOT / "frontend" / "package.json").is_file():
        try:
            p = subprocess.run(["npm", "audit", "--json"], cwd=ROOT / "frontend",
                               capture_output=True, text=True, timeout=30)
            if p.stdout.strip().startswith("{"):
                data = json.loads(p.stdout)
                OUT.mkdir(parents=True, exist_ok=True)
                audit_path.write_text(p.stdout, encoding="utf-8")
        except Exception:
            data = None
    if data is None and audit_path.is_file():
        try:
            data = json.loads(audit_path.read_text(encoding="utf-8"))
        except Exception:
            data = None
    if not data:
        return findings

    for pkg, info in (data.get("vulnerabilities") or {}).items():
        sev = str(info.get("severity", "moderate")).upper()
        via = info.get("via") or []
        advisory_id = f"NPM-{pkg}"
        title = f"{pkg}: vulnerable npm package"
        for v in via:
            if isinstance(v, dict):
                advisory_id = str(v.get("source") or advisory_id)
                title = f"{pkg}: {v.get('title', title)}"
                break
        waived = advisory_id in active_waivers or pkg in active_waivers
        fix_info = info.get("fixAvailable")
        fix_cmd = "Run `cd frontend && npm audit fix`" if fix_info else "Check upstream package for patched release."
        findings.append(_finding(
            sev, "npm-cve", title, f"frontend/package.json ({pkg})",
            f"Severity {sev} in npm package '{pkg}'.", fix_cmd,
            finding_id=advisory_id, waived=waived,
        ))
    return findings


def _scan_pip_audit(active_waivers: dict[str, dict]) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    audit_path = OUT / "pip_audit.json"
    data = None
    if shutil.which("pip-audit"):
        try:
            p = subprocess.run(
                ["pip-audit", "-r", "requirements.txt", "--format", "json", "--progress-spinner", "off"],
                cwd=BACKEND, capture_output=True, text=True, timeout=60,
            )
            if p.stdout.strip().startswith("{") or p.stdout.strip().startswith("["):
                data = json.loads(p.stdout)
                OUT.mkdir(parents=True, exist_ok=True)
                audit_path.write_text(p.stdout, encoding="utf-8")
        except Exception:
            data = None
    if data is None and audit_path.is_file():
        try:
            data = json.loads(audit_path.read_text(encoding="utf-8"))
        except Exception:
            data = None
    if not data:
        return findings

    deps = data.get("dependencies", data) if isinstance(data, dict) else data
    for dep in deps or []:
        pkg = dep.get("name", "")
        ver = dep.get("version", "")
        for v in dep.get("vulns") or []:
            vid = str(v.get("id", ""))
            fixes = v.get("fix_versions") or []
            waived = vid in active_waivers or pkg in active_waivers
            fix_str = f"Upgrade {pkg}=={ver} -> {fixes[0]}" if fixes else f"No upstream fix yet for {pkg}=={ver}"
            findings.append(_finding(
                "HIGH", "pip-cve", f"{pkg}=={ver} ({vid})", f"backend/requirements.txt ({pkg})",
                v.get("description", "")[:240] or f"Known vulnerability {vid} in {pkg}.",
                fix_str, finding_id=vid, waived=waived,
            ))
    return findings


def _scan_containers_and_k8s() -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for df in (BACKEND / "Dockerfile", ROOT / "frontend" / "Dockerfile"):
        if not df.is_file():
            continue
        rel = str(df.relative_to(ROOT)).replace("\\", "/")
        txt = df.read_text(encoding="utf-8", errors="ignore")
        if re.search(r"^\s*FROM\s+\S+:latest\b", txt, re.M):
            findings.append(_finding(
                "HIGH", "container", f"Unpinned ':latest' base image in {rel}", rel,
                "Using :latest makes builds non-reproducible and can pull breaking/vulnerable layers.",
                "Pin an explicit version tag (e.g. python:3.11-slim or node:20-alpine).",
                finding_id=f"DOCKER-LATEST-{rel}",
            ))
        if not re.search(r"^\s*USER\s+(?!root\b)\S+", txt, re.M):
            findings.append(_finding(
                "MEDIUM", "container", f"Container runs as root in {rel}", rel,
                "Running container processes as root increases blast radius on compromise.",
                "Add a non-root USER instruction in the Dockerfile.",
                finding_id=f"DOCKER-ROOT-{rel}",
            ))

    k8s_dir = ROOT / "k8s"
    if k8s_dir.is_dir():
        for kf in sorted(k8s_dir.glob("*.yaml")):
            rel = str(kf.relative_to(ROOT)).replace("\\", "/")
            txt = kf.read_text(encoding="utf-8", errors="ignore")
            if "privileged: true" in txt:
                findings.append(_finding(
                    "CRITICAL", "k8s", f"Privileged container in {rel}", rel,
                    "privileged: true grants host-level root capabilities.",
                    "Remove privileged: true and drop capabilities.",
                    finding_id=f"K8S-PRIV-{rel}",
                ))
    return findings


def run_stage_2(policy: dict[str, Any]) -> dict[str, Any]:
    """Stage 2: Dependency, Container & IaC Gate."""
    active_waivers, expired_waivers = _active_waivers(policy)
    findings = _scan_pip_audit(active_waivers) + _scan_npm_audit(active_waivers) + _scan_containers_and_k8s()
    for w in expired_waivers:
        findings.append(_finding(
            "HIGH", "policy", f"Expired security waiver: {w.get('id')}",
            "security-policy.yaml",
            f"Waiver for {w.get('package')} expired on {w.get('expires_at')}.",
            "Upgrade the package or renew the waiver with a new expiry date.",
            finding_id=f"WAIVER-EXPIRED-{w.get('id')}",
        ))
    block_sevs = set(policy.get("gate", {}).get("block_severities") or ["CRITICAL", "HIGH"])
    blocked = any(f["severity"] in block_sevs and not f["waived"] for f in findings)
    waived_count = sum(1 for f in findings if f["waived"])
    status = "BLOCKED" if blocked else ("WAIVED" if waived_count else "PASSED")
    return {
        "stage": 2,
        "name": "Dependency & Container Gate",
        "status": status,
        "summary": f"{len(findings)} finding(s) ({waived_count} waived)",
        "findings": findings,
    }


def _check_pr_security_regression() -> list[dict[str, Any]]:
    """History-aware PR check: warn if recently modified files are security-critical and have past security history."""
    if not (ROOT / ".git").exists() or not shutil.which("git"):
        return []
    sec_tokens = ("guard", "auth", "sanitizer", "security", "webhook", "token", "secret")
    try:
        p = subprocess.run(
            ["git", "diff", "--name-only", "HEAD"],
            cwd=ROOT, capture_output=True, text=True, timeout=10,
        )
        changed = [f.strip() for f in p.stdout.splitlines() if f.strip()]
    except Exception:
        return []
    touched = [f for f in changed if any(tok in f.lower() for tok in sec_tokens)]
    if not touched:
        return []
    return [_finding(
        "LOW", "pr-history",
        f"Security-sensitive file(s) modified ({len(touched)})",
        ", ".join(touched[:3]),
        "Changes touch security-critical paths; verify against past security PRs/issues in ReadMind.",
        "Run `python -m devops.ai_pr_review` or query ReadMind for past security decisions on these files.",
        finding_id="PR-HISTORY-SEC-CHECK",
    )]


def run_stage_3(policy: dict[str, Any], run_tests: bool = False) -> dict[str, Any]:
    """Stage 3: ReadMind Knowledge & AI Security Gate."""
    findings: list[dict[str, Any]] = []
    audit = audit_indexed_repos(INDEX_DIR)
    if audit.get("unredacted_count", 0) > 0:
        for item in audit["unredacted_secrets"][:5]:
            findings.append(_finding(
                "HIGH", "kb-secret",
                f"Unredacted secret in indexed repo {item['repo']}",
                f"{item['repo']}/{item['id']}",
                f"Indexed {item['type']} contains {', '.join(item['labels'])}.",
                "Re-run ingestion with ingestion.sanitizer enabled to redact before indexing.",
                finding_id=f"KB-SECRET-{item['repo']}-{item['id']}",
            ))
    findings.extend(_check_pr_security_regression())

    if run_tests:
        env = {**os.environ, "LLM_PROVIDER": "mock", "EMBED_MODEL": "hash", "WARMUP": "false"}
        p = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
             "tests/test_guardrails.py", "tests/test_devops_security.py", "tests/test_security_pipeline.py"],
            cwd=BACKEND, env=env, capture_output=True, text=True, timeout=120,
        )
        if p.returncode != 0:
            findings.append(_finding(
                "CRITICAL", "ai-security-tests", "Adversarial & API security tests failed",
                "backend/tests/",
                (p.stdout + "\n" + p.stderr).strip()[-400:],
                "Fix the failing security/guardrail test before deploying.",
                finding_id="AI-SEC-TESTS-FAIL",
            ))

    block_sevs = set(policy.get("gate", {}).get("block_severities") or ["CRITICAL", "HIGH"])
    blocked = any(f["severity"] in block_sevs and not f["waived"] for f in findings)
    return {
        "stage": 3,
        "name": "ReadMind AI & Knowledge Gate",
        "status": "BLOCKED" if blocked else "PASSED",
        "summary": f"{audit.get('repos_audited', 0)} indexed repo(s) audited · {len(findings)} finding(s)",
        "audit": audit,
        "findings": findings,
    }


def _generate_sbom() -> dict[str, Any]:
    """Generate CycloneDX 1.5 JSON SBOMs for backend (Python) + frontend (npm) and check licenses."""
    OUT.mkdir(parents=True, exist_ok=True)
    py_components = []
    restricted_licenses: list[str] = []
    for dist in sorted(metadata.distributions(), key=lambda d: d.metadata["Name"].lower()):
        name = dist.metadata["Name"]
        ver = dist.version
        lic = (dist.metadata.get("License") or "").strip()
        if any(tag in lic.upper() for tag in ("AGPL", "GPL-3")):
            restricted_licenses.append(f"{name} ({lic[:30]})")
        py_components.append({
            "type": "library",
            "name": name,
            "version": ver,
            "purl": f"pkg:pypi/{name.lower()}@{ver}",
        })
    sbom_be = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {"timestamp": dt.datetime.now(dt.timezone.utc).isoformat()},
        "components": py_components,
    }
    be_path = OUT / "sbom-backend.json"
    be_path.write_text(json.dumps(sbom_be, indent=2), encoding="utf-8")

    fe_components = []
    lock_path = ROOT / "frontend" / "package-lock.json"
    if lock_path.is_file():
        try:
            lock = json.loads(lock_path.read_text(encoding="utf-8"))
            for pkg_path, info in (lock.get("packages") or {}).items():
                if not pkg_path:
                    continue
                name = pkg_path.split("node_modules/")[-1]
                ver = info.get("version", "")
                fe_components.append({
                    "type": "library",
                    "name": name,
                    "version": ver,
                    "purl": f"pkg:npm/{name}@{ver}",
                })
        except Exception:
            pass
    fe_path = OUT / "sbom-frontend.json"
    fe_path.write_text(json.dumps({
        "bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
        "metadata": {"timestamp": dt.datetime.now(dt.timezone.utc).isoformat()},
        "components": fe_components,
    }, indent=2), encoding="utf-8")

    rel_be = str(be_path.relative_to(ROOT)) if be_path.is_relative_to(ROOT) else str(be_path)
    rel_fe = str(fe_path.relative_to(ROOT)) if fe_path.is_relative_to(ROOT) else str(fe_path)
    return {
        "path": rel_be,
        "components": len(py_components),
        "frontend_path": rel_fe,
        "frontend_components": len(fe_components),
        "restricted_licenses": restricted_licenses[:10],
    }


def run_stage_4(prior_stages: list[dict[str, Any]]) -> dict[str, Any]:
    """Stage 4: Build & SBOM Gate (blocked if Stages 1-3 failed)."""
    prior_blocked = [s["name"] for s in prior_stages if s["status"] == "BLOCKED"]
    sbom = _generate_sbom()
    if prior_blocked:
        return {
            "stage": 4,
            "name": "Build & SBOM Gate",
            "status": "BLOCKED",
            "summary": f"Blocked by: {', '.join(prior_blocked)}",
            "sbom": sbom,
            "findings": [_finding(
                "HIGH", "gate", "Build blocked by earlier security gate",
                "CI/CD Pipeline", f"Stages blocked: {', '.join(prior_blocked)}",
                "Resolve all BLOCKED findings in Stages 1–3 and re-run.",
                finding_id="STAGE4-BLOCKED",
            )],
        }
    return {
        "stage": 4,
        "name": "Build & SBOM Gate",
        "status": "PASSED",
        "summary": f"SBOMs generated ({sbom['components']} Python + {sbom['frontend_components']} npm) · Ready to release",
        "sbom": sbom,
        "findings": [],
    }


def run(run_tests: bool = False) -> dict[str, Any]:
    policy = load_policy()
    active_waivers, expired_waivers = _active_waivers(policy)
    s1 = run_stage_1(policy)
    s2 = run_stage_2(policy)
    s3 = run_stage_3(policy, run_tests=run_tests)
    s4 = run_stage_4([s1, s2, s3])
    stages = [s1, s2, s3, s4]
    overall = "BLOCKED" if any(s["status"] == "BLOCKED" for s in stages) else (
        "WAIVED" if any(s["status"] == "WAIVED" for s in stages) else "PASSED"
    )
    totals = {
        "total_findings": sum(len(s["findings"]) for s in stages),
        "critical": sum(1 for s in stages for f in s["findings"] if f["severity"] == "CRITICAL" and not f["waived"]),
        "high": sum(1 for s in stages for f in s["findings"] if f["severity"] == "HIGH" and not f["waived"]),
        "medium": sum(1 for s in stages for f in s["findings"] if f["severity"] in {"MEDIUM", "MODERATE"} and not f["waived"]),
        "waived": sum(1 for s in stages for f in s["findings"] if f["waived"]),
    }

    OUT.mkdir(parents=True, exist_ok=True)
    hist_path = OUT / "security_history.json"
    history = json.loads(hist_path.read_text(encoding="utf-8")) if hist_path.is_file() else []
    now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
    history.insert(0, {"generated_at": now_iso, "overall_status": overall, **totals})
    history = history[:20]
    hist_path.write_text(json.dumps(history, indent=2), encoding="utf-8")

    report = {
        "generated_at": now_iso,
        "overall_status": overall,
        "policy_file": "security-policy.yaml",
        "stages": stages,
        "totals": totals,
        "waivers": {"active": list(active_waivers.values()), "expired": expired_waivers},
        "history": history,
    }
    (OUT / "security_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def load_or_run() -> dict[str, Any]:
    p = OUT / "security_report.json"
    if p.is_file():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return run(run_tests=False)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--strict", action="store_true", help="Exit 1 if any stage is BLOCKED")
    ap.add_argument("--tests", action="store_true", help="Also run adversarial security pytest subset in Stage 3")
    args = ap.parse_args(argv)
    rep = run(run_tests=args.tests)
    for st in rep["stages"]:
        print(f"Stage {st['stage']} [{st['status']}] {st['name']} — {st['summary']}")
    return 1 if (args.strict and rep["overall_status"] == "BLOCKED") else 0


if __name__ == "__main__":
    sys.exit(main())
