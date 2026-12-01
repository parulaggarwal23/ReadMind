"""pytest plugin: writes a JSON test report the DevOps Health tab can show.

    pytest --devops-report=data/devops/backend_tests.json
    pytest -p devops.pytest_report --devops-report=...   (when not loaded via conftest)

Tests tag the issue they cover and the user journey they belong to:

    @pytest.mark.issue("DEV-01")
    @pytest.mark.journey("Delete a repository")
    def test_delete_rejects_path_traversal(): '''User story in one line.'''
"""
from __future__ import annotations

import json
import os
import platform
import subprocess
import time
from pathlib import Path

import pytest

_results: list[dict] = []
_started = time.time()


def pytest_addoption(parser):
    parser.addoption("--devops-report", default=None, help="write the DevOps JSON test report here")
    parser.addoption("--devops-suite", default="backend", help="suite name stored in the report")


def pytest_configure(config):
    config.addinivalue_line("markers", "issue(id): DevOps issue id this test covers (see devops/issues.yaml)")
    config.addinivalue_line("markers", "journey(name): user journey this test belongs to")
    config.addinivalue_line("markers", "infra: infrastructure / manifest test")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    rep.devops_issues = [m.args[0] for m in item.iter_markers("issue") if m.args]
    journeys = [m.args[0] for m in item.iter_markers("journey") if m.args]
    rep.devops_journey = journeys[0] if journeys else None
    rep.devops_infra = item.get_closest_marker("infra") is not None
    doc = (getattr(item, "obj", None).__doc__ or "") if getattr(item, "obj", None) else ""
    rep.devops_doc = " ".join(doc.split())


def pytest_runtest_logreport(report):
    # one row per test: the call phase, or setup/teardown when they failed or skipped the test
    if report.when == "call" or (report.when == "setup" and report.outcome != "passed"):
        message = ""
        if report.failed:
            crash = getattr(report.longrepr, "reprcrash", None)
            message = crash.message if crash else str(report.longrepr)[:500]
        elif report.skipped and isinstance(report.longrepr, tuple):
            message = report.longrepr[2]
        _results.append({
            "id": report.nodeid,
            "name": report.nodeid.split("::")[-1],
            "file": report.nodeid.split("::")[0],
            "outcome": report.outcome,          # passed | failed | skipped
            "duration_s": round(report.duration, 3),
            "issues": getattr(report, "devops_issues", []),
            "journey": getattr(report, "devops_journey", None),
            "kind": "infra" if getattr(report, "devops_infra", False) else "api",
            "description": getattr(report, "devops_doc", ""),
            "message": message[:600],
            "details": str(report.longrepr)[-2500:] if report.failed else "",
        })


def _git_sha() -> str:
    sha = os.getenv("GITHUB_SHA") or os.getenv("GIT_SHA")
    if sha:
        return sha[:10]
    try:
        return subprocess.run(["git", "rev-parse", "--short=10", "HEAD"], capture_output=True, text=True,
                              timeout=5).stdout.strip() or "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


def pytest_sessionfinish(session, exitstatus):
    path = session.config.getoption("--devops-report")
    if not path:
        return
    counts = {k: sum(1 for r in _results if r["outcome"] == k) for k in ("passed", "failed", "skipped")}
    report = {
        "suite": session.config.getoption("--devops-suite"),
        "runner": "pytest",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "git_sha": _git_sha(),
        "python": platform.python_version(),
        "duration_s": round(time.time() - _started, 2),
        "counts": counts,
        "tests": _results,
    }
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1), encoding="utf-8")
