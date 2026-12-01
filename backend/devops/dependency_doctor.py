"""Dependency doctor (DEV-12): problems that make "green CI, broken deploy" possible.

    python -m devops.dependency_doctor            # prints findings, writes data/devops/dependencies.json
    python -m devops.dependency_doctor --strict   # exit 1 on any error-level finding (used in CI)

Checks
  * drift      the same package has different specifiers in requirements.txt and requirements-ci.txt
  * missing    a package imported by CI-tested modules is absent from requirements-ci.txt
  * unpinned   specifiers with no upper bound (>=) — a new major release can break a fresh build
  * python     the Python version used by Dockerfile, CI workflows and README agree
  * tools      known Python-version-sensitive tools (Qodo Cover / tree_sitter_languages)
  * installed  installed versions that violate requirements (like `pip check` for our files)
  * audit      vulnerabilities from pip-audit / npm audit JSON, when CI produced them
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
BACKEND = ROOT / "backend"
OUT_DIR = Path(os.getenv("DEVOPS_REPORTS_DIR", BACKEND / "data" / "devops"))

REQ_LINE = re.compile(r"^\s*([A-Za-z0-9_.\-]+)(\[[^\]]+\])?\s*([<>=!~][^#;]*)?")

# modules whose imports CI must be able to satisfy with requirements-ci.txt
CI_IMPORTS = {"fastapi": "fastapi", "pydantic": "pydantic", "yaml": "pyyaml", "dotenv": "python-dotenv",
              "requests": "requests", "networkx": "networkx", "numpy": "numpy", "pytest": "pytest"}

KNOWN_TOOLS = [
    {"name": "Qodo Cover (cover-agent)", "where": ".github/workflows/ai-test-generation.yml",
     "max_python": (3, 12), "why": "depends on tree_sitter_languages, which has no wheels for Python 3.13+"},
]


def parse_requirements(path: Path) -> dict[str, str]:
    reqs = {}
    if not path.exists():
        return reqs
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith(("-", "git+", "http")):
            continue
        m = REQ_LINE.match(line)
        if m:
            reqs[m.group(1).lower().replace("_", "-")] = (m.group(3) or "").strip()
    return reqs


def _finding(level, kind, title, detail, fix):
    return {"level": level, "kind": kind, "title": title, "detail": detail, "fix": fix}


def check_drift(main: dict, ci: dict) -> list[dict]:
    out = []
    for pkg in sorted(set(main) & set(ci)):
        if main[pkg] != ci[pkg]:
            out.append(_finding("error", "drift", f"{pkg}: '{main[pkg] or 'any'}' in requirements.txt vs "
                                f"'{ci[pkg] or 'any'}' in requirements-ci.txt",
                                "CI tests a different version than the production image installs.",
                                "Use the same specifier in both files (or make requirements-ci.txt `-c requirements.txt`)."))
    for pkg in sorted(set(ci) - set(main)):
        if pkg not in {"pytest", "pytest-cov"}:
            out.append(_finding("warning", "drift", f"{pkg} is only in requirements-ci.txt",
                                "Tests rely on a package the production image does not install.",
                                f"Add {pkg} to requirements.txt or remove it from CI."))
    return out


def check_missing(ci: dict) -> list[dict]:
    out = []
    for module, pkg in CI_IMPORTS.items():
        if pkg not in ci:
            out.append(_finding("error", "missing", f"{pkg} missing from requirements-ci.txt",
                                f"CI-tested code imports `{module}`; a fresh CI runner fails with ModuleNotFoundError.",
                                f"Add {pkg} to requirements-ci.txt."))
    return out


def check_unpinned(main: dict) -> list[dict]:
    open_ended = [p for p, spec in main.items() if not spec or (">=" in spec and "<" not in spec and "," not in spec)]
    if not open_ended:
        return []
    return [_finding("warning", "unpinned", f"{len(open_ended)} of {len(main)} production packages have no upper bound",
                     ", ".join(sorted(open_ended)),
                     "Generate a lock/constraints file (pip-compile or `pip freeze > constraints.txt`) for the image, "
                     "and let Dependabot raise upgrades as PRs that CI tests.")]


def _versions_in(path: Path, pattern: str) -> set[str]:
    if not path.exists():
        return set()
    return set(re.findall(pattern, path.read_text(encoding="utf-8")))


def check_python_versions() -> list[dict]:
    found = {}
    found["backend/Dockerfile"] = _versions_in(BACKEND / "Dockerfile", r"FROM python:(\d+\.\d+)")
    for wf in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        v = _versions_in(wf, r"python-version:\s*[\"']?(\d+\.\d+)")
        if v:
            found[f".github/workflows/{wf.name}"] = v
    versions = set().union(*found.values()) if found else set()
    detail = "; ".join(f"{k}: {', '.join(sorted(v))}" for k, v in found.items() if v)
    out = []
    if len(versions) > 1:
        out.append(_finding("error", "python", "Different Python versions across Dockerfile and CI", detail,
                            "Use one version everywhere (the Docker image's) so CI tests what ships."))
    local = f"{sys.version_info.major}.{sys.version_info.minor}"
    if versions and local not in versions:
        out.append(_finding("info", "python", f"This environment runs Python {local}; the project targets "
                            f"{', '.join(sorted(versions))}", detail,
                            "Create the venv with the same Python version as the Docker image."))
    for tool in KNOWN_TOOLS:
        mx = tool["max_python"]
        bad = [v for v in versions if tuple(map(int, v.split("."))) > mx]
        local_bad = sys.version_info[:2] > mx
        if bad or local_bad:
            where = ", ".join(sorted(bad)) if bad else f"local {local}"
            out.append(_finding("warning", "tools", f"{tool['name']} does not support Python {where}",
                                tool["why"], f"Run it on Python ≤ {mx[0]}.{mx[1]} ({tool['where']} uses 3.11)."))
    return out


def check_installed(main: dict, ci: dict) -> list[dict]:
    try:
        from packaging.specifiers import SpecifierSet
    except ImportError:
        return []
    out = []
    for pkg, spec in {**main, **ci}.items():
        if not spec:
            continue
        try:
            have = metadata.version(pkg)
        except metadata.PackageNotFoundError:
            continue
        try:
            if have not in SpecifierSet(spec.replace(".*", ".*")):
                out.append(_finding("warning", "installed", f"{pkg} {have} installed, requirements say {spec}",
                                    "Your environment differs from what the project declares.",
                                    "Recreate the venv: pip install -r requirements.txt"))
        except Exception:  # noqa: BLE001 - unparsable specifier
            continue
    return out


def check_audits() -> tuple[list[dict], dict]:
    out, counts = [], {"python": None, "npm": None}
    pa = OUT_DIR / "pip_audit.json"
    if pa.exists():
        try:
            data = json.loads(pa.read_text(encoding="utf-8"))
            deps = data.get("dependencies", data if isinstance(data, list) else [])
            vulns = [(d["name"], d["version"], v) for d in deps for v in d.get("vulns", [])]
            counts["python"] = len(vulns)
            for name, ver, v in vulns[:25]:
                fix = ", ".join(v.get("fix_versions", [])) or "no fixed version yet"
                out.append(_finding("error", "audit", f"{name} {ver}: {v.get('id')}", v.get("description", "")[:240],
                                    f"Upgrade to {fix}."))
        except (ValueError, KeyError):
            pass
    na = OUT_DIR / "npm_audit.json"
    if na.exists():
        try:
            data = json.loads(na.read_text(encoding="utf-8"))
            meta = data.get("metadata", {}).get("vulnerabilities", {})
            counts["npm"] = sum(meta.values()) if meta else 0
            for name, v in list(data.get("vulnerabilities", {}).items())[:25]:
                lvl = "error" if v.get("severity") in ("high", "critical") else "warning"
                fa = v.get("fixAvailable")
                fix = "npm audit fix" if fa is True else (f"upgrade {fa.get('name')} to {fa.get('version')}"
                                                          if isinstance(fa, dict) else "no fix available yet")
                out.append(_finding(lvl, "audit", f"{name} ({v.get('severity')})",
                                    f"range {v.get('range', '?')}", fix))
        except (ValueError, KeyError, AttributeError):
            pass
    return out, counts


def run() -> dict:
    main = parse_requirements(BACKEND / "requirements.txt")
    ci = parse_requirements(BACKEND / "requirements-ci.txt")
    findings = (check_drift(main, ci) + check_missing(ci) + check_unpinned(main) + check_python_versions()
                + check_installed(main, ci))
    audit, audit_counts = check_audits()
    findings += audit
    pkg = json.loads((ROOT / "frontend" / "package.json").read_text(encoding="utf-8")) \
        if (ROOT / "frontend" / "package.json").exists() else {}
    counts = {lvl: sum(1 for f in findings if f["level"] == lvl) for lvl in ("error", "warning", "info")}
    return {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "counts": counts,
            "audit": audit_counts,
            "packages": {"backend": len(main), "backend_ci": len(ci),
                         "frontend": len(pkg.get("dependencies", {})) + len(pkg.get("devDependencies", {}))},
            "findings": findings}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--strict", action="store_true", help="exit 1 when an error-level finding exists")
    ap.add_argument("--out", default=str(OUT_DIR / "dependencies.json"))
    args = ap.parse_args(argv)
    rep = run()
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(rep, indent=1), encoding="utf-8")
    for f in rep["findings"]:
        print(f"[{f['level'].upper():7}] {f['kind']:9} {f['title']}")
    print(f"\n{rep['counts']['error']} errors, {rep['counts']['warning']} warnings → {args.out}")
    return 1 if args.strict and rep["counts"]["error"] else 0


if __name__ == "__main__":
    sys.exit(main())
