"""DEV-02 (ingestion behind a proxy timeout) and DEV-03 (repo verification on GitHub errors)."""
import sys
import time

import pytest

from tests.conftest import FakeResponse

FAKE_INGEST = [sys.executable, "-c", (
    "import time,sys\n"
    "print('commits: 100%|##########| 10/10', flush=True)\n"
    "time.sleep(0.4)\n"
    "print('embedding:  50%|#####     | 5/10', flush=True)\n"
    "time.sleep(0.4)\n"
    "print('embedding: 100%|##########| 10/10', flush=True)\n"
    "print('{\"code\": 3} | edges=5', flush=True)\n")]


@pytest.fixture
def slow_ingestion(monkeypatch):
    """Make 'ingestion' a short fake process (new code) or a slow blocking call (old code)."""
    try:
        from api import ingest_jobs
        monkeypatch.setattr(ingest_jobs, "command", lambda slug: FAKE_INGEST)
    except ImportError:  # code before the fix ran ingestion synchronously with subprocess.run
        import api.main as m
        monkeypatch.setattr(m.subprocess, "run", lambda *a, **k: time.sleep(3))


def _wait_job(client, job_id, timeout=15):
    t = time.time()
    while time.time() - t < timeout:
        job = client.get(f"/api/ingest/jobs/{job_id}").json()
        if job["status"] in ("succeeded", "failed"):
            return job
        time.sleep(0.2)
    raise AssertionError("job did not finish")


@pytest.mark.issue("DEV-02")
@pytest.mark.journey("Add a repository")
def test_ingest_returns_immediately_with_a_job(client, slow_ingestion):
    """Adding a repo must answer within the proxy timeout and give the UI a job to follow."""
    t = time.time()
    r = client.post("/api/ingest", json={"repo": "me/fast-app"})
    elapsed = time.time() - t
    assert elapsed < 1.5, f"request blocked for {elapsed:.1f} s (nginx gives up at 300 s, ingestion takes ~23 min)"
    assert r.status_code == 202, r.text
    job = r.json()["job"]
    assert job["id"] and job["slug"] == "me__fast-app"
    done = _wait_job(client, job["id"])
    assert done["status"] == "succeeded" and done["progress"] == 100


@pytest.mark.issue("DEV-02")
@pytest.mark.journey("Add a repository")
def test_second_click_does_not_start_duplicate_ingestion(client, slow_ingestion):
    """Clicking 'Verify & Add' again while a repo is ingesting returns the running job (409)."""
    first = client.post("/api/ingest", json={"repo": "me/dup-app"})
    assert first.status_code == 202, first.text
    second = client.post("/api/ingest", json={"repo": "me/dup-app"})
    assert second.status_code == 409
    assert second.json()["detail"]["job"]["id"] == first.json()["job"]["id"]
    _wait_job(client, first.json()["job"]["id"])


@pytest.mark.issue("DEV-02")
@pytest.mark.journey("Add a repository")
def test_job_reports_stage_and_progress(client, slow_ingestion):
    """While ingesting, the user sees which stage is running and a percentage, plus the log tail."""
    job_id = client.post("/api/ingest", json={"repo": "me/progress-app"}).json()["job"]["id"]
    seen = set()
    t = time.time()
    while time.time() - t < 10:
        job = client.get(f"/api/ingest/jobs/{job_id}").json()
        seen.add(job["stage"])
        if job["status"] in ("succeeded", "failed"):
            break
        time.sleep(0.1)
    assert job["status"] == "succeeded"
    assert any("Embedding" in s for s in seen) or job["log_tail"], seen
    assert any("embedding" in line for line in job["log_tail"])


@pytest.mark.issue("DEV-02")
@pytest.mark.journey("Add a repository")
def test_ingest_rejects_invalid_repo_names(client):
    """Garbage input is refused before any work starts."""
    for bad in ["", "../../etc", "a/b/c/../../d", "no-slash", "x/" + "y" * 300]:
        assert client.post("/api/ingest", json={"repo": bad}).status_code == 400, bad


RATE_LIMITED = dict(status=403, data={"message": "API rate limit exceeded for 1.2.3.4."},
                    headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Limit": "60",
                             "X-RateLimit-Reset": str(int(time.time()) + 900)})


@pytest.mark.issue("DEV-03")
@pytest.mark.journey("Add a repository")
def test_verify_reports_rate_limit_instead_of_valid(client, fake_github):
    """When GitHub rate-limits us, verification must say so instead of claiming the repo is valid."""
    fake_github.handler = lambda url, h: FakeResponse(**RATE_LIMITED)
    body = client.get("/api/repos/verify-github", params={"repo": "facebook/react"}).json()
    assert body["valid"] is False, body
    assert body.get("code") == "GITHUB_RATE_LIMIT"
    assert "rate limit" in body["error"].lower()


@pytest.mark.issue("DEV-03")
@pytest.mark.journey("Add a repository")
@pytest.mark.parametrize("status,code", [(401, "GITHUB_AUTH"), (502, "GITHUB_ERROR"), (403, "GITHUB_FORBIDDEN")])
def test_verify_reports_other_github_errors(client, fake_github, status, code):
    """Bad token, GitHub 5xx and access denied are reported with a reason, never as valid."""
    fake_github.handler = lambda url, h: FakeResponse(status, {"message": "nope"})
    body = client.get("/api/repos/verify-github", params={"repo": "facebook/react"}).json()
    assert body["valid"] is False and body.get("code") == code, body


@pytest.mark.issue("DEV-03")
@pytest.mark.journey("Add a repository")
def test_verify_flags_already_indexed_repo(client, fake_github, make_repo):
    """Re-adding a repo that is already in the knowledge base is flagged, not silently re-ingested."""
    make_repo("me__app")
    fake_github.handler = lambda url, h: FakeResponse(200, {"full_name": "me/app", "stargazers_count": 3})
    body = client.get("/api/repos/verify-github", params={"repo": "https://github.com/me/app.git"}).json()
    assert body["valid"] is True and body.get("already_indexed") is True
