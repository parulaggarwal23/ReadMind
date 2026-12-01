"""The DevOps tooling itself: CI failure classifier, report collector, fault lab API, dependency doctor."""
import pytest

from devops import ci_analyzer, test_report

LOGS = {
    "dependency_resolution": "ERROR: Cannot install -r requirements.txt because these package versions have "
                             "conflicting dependencies.\nERROR: ResolutionImpossible: for help visit ...",
    "python_version": "Building wheel for tree-sitter-languages (pyproject.toml) ... error\n"
                      "ERROR: Failed building wheel for tree_sitter_languages",
    "missing_module": "E   ModuleNotFoundError: No module named 'httpx'",
    "test_failure": "FAILED tests/test_citations.py::test_verify - AssertionError: assert 1 == 2\n"
                    "========= 1 failed, 40 passed in 3.2s =========",
    "frontend_build": "x Build failed in 1.2s\nerror during build:\nsrc/App.jsx (12:4): Expected '}' but found ')'",
    "docker_build": "ERROR [backend 5/7] RUN pip install -r requirements.txt\nfailed to solve: process did not complete",
    "timeout": "##[error]The job running on runner GitHub Actions 3 has exceeded the maximum execution time of 360 minutes.",
    "rate_limit_network": "requests.exceptions.HTTPError: 403 Forbidden: API rate limit exceeded for 140.82.1.1",
    "missing_secret": "::error::Add a GEMINI_API_KEY (or OPENAI_API_KEY) repository secret",
    "syntax_error": "*** Error compiling './rag/llm.py'...\n  SyntaxError: invalid syntax",
}


@pytest.mark.parametrize("expected", list(LOGS))
def test_ci_failures_are_classified(expected):
    c = ci_analyzer.classify(LOGS[expected])
    assert c["id"] == expected, (expected, c)
    assert c["fix"] and c["evidence"]


def test_unknown_failure_is_reported_as_unclassified():
    assert ci_analyzer.classify("something odd happened")["id"] == "unknown"


def test_playwright_report_is_normalised():
    raw = {"stats": {"startTime": "2026-11-24T10:00:00Z", "duration": 1500},
           "suites": [{"title": "journeys.spec.js", "file": "journeys.spec.js", "specs": [], "suites": [{
               "title": "Add a repository", "file": "journeys.spec.js", "specs": [{
                   "title": "shows progress instead of 504", "file": "journeys.spec.js", "annotations": [],
                   "tests": [{"status": "unexpected", "projectName": "chromium",
                              "annotations": [{"type": "issue", "description": "DEV-02"},
                                              {"type": "user", "description": "User adds a repo"}],
                              "results": [{"status": "failed", "duration": 1200,
                                           "error": {"message": "\x1b[31mTimeout\x1b[0m"},
                                           "attachments": [{"contentType": "image/png",
                                                            "path": "/x/backend/data/devops/e2e-artifacts/a/shot.png"}]}]}]}]}]}]}
    rep = test_report.normalize_playwright(raw)
    t = rep["tests"][0]
    assert t["outcome"] == "failed" and t["issues"] == ["DEV-02"] and t["message"] == "Timeout"
    assert t["screenshots"] == ["e2e-artifacts/a/shot.png"] and t["id"].startswith("Add a repository")


def test_report_lists_every_catalog_issue(client):
    body = client.get("/api/devops/tests").json()
    ids = [i["id"] for i in body["issues"]]
    assert ids == [f"DEV-{n:02d}" for n in range(1, 18)]
    assert all(i["status"] in ("fixed", "open", "untested") for i in body["issues"])


def test_fault_lab_toggles(client):
    r = client.post("/api/devops/faults", json={"name": "llm_quota", "enabled": True})
    assert r.status_code == 200
    assert next(f for f in r.json()["faults"] if f["name"] == "llm_quota")["enabled"] is True
    assert client.post("/api/devops/faults", json={"name": "nope", "enabled": True}).status_code == 404
    client.post("/api/devops/faults/reset")
    assert not any(f["enabled"] for f in client.get("/api/devops/faults").json()["faults"])


def test_injected_quota_fault_reaches_the_user_as_429(client, monkeypatch):
    import types
    import api.main as m
    import rag.pipeline as p
    stub = types.SimpleNamespace(stats={"github": "me/app"}, docs={})
    monkeypatch.setattr(m, "get_index", lambda s: stub)
    monkeypatch.setattr(p, "get_index", lambda s: stub)
    client.post("/api/devops/faults", json={"name": "llm_quota", "enabled": True})
    r = client.post("/api/ask", json={"repo": "me__app", "question": "Why?", "condition": "llm_only"})
    assert r.status_code == 429 and r.json()["detail"]["code"] == "LLM_QUOTA"


def test_artifact_endpoint_cannot_read_other_files(client):
    assert client.get("/api/devops/artifact", params={"path": "../../config.py"}).status_code == 404


def test_dependency_doctor_runs():
    from devops import dependency_doctor
    rep = dependency_doctor.run()
    assert {"error", "warning", "info"} <= set(rep["counts"]) and isinstance(rep["findings"], list)
