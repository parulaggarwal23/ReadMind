"""DEV-07 (GitHub polling quota), DEV-08 (health/readiness), DEV-09 (stale index cache),
DEV-11 (version endpoint), DEV-12 (dependency drift), DEV-17 (concurrent sync)."""
import json
import time
import types

import pytest

from config import INDEX_DIR
from tests.conftest import FakeResponse


# ------------------------------------------------------------------ DEV-07
@pytest.fixture
def polled_repo(monkeypatch, make_repo):
    slug = make_repo("me__app")
    import api.sync_manager as sm
    monkeypatch.setattr(sm, "get_index", lambda s: types.SimpleNamespace(stats={"github": "me/app"}, docs={}))
    sm.PENDING_UPDATES.clear()
    sm.BASE_SEEN_REMOTE_SHA.clear()
    return slug


COMMITS = [{"sha": "a" * 40, "commit": {"message": "m", "author": {"name": "x", "date": "2026-01-01"}}}]


@pytest.mark.issue("DEV-07")
@pytest.mark.journey("Live GitHub updates")
def test_many_open_tabs_cause_one_github_call(client, fake_github, polled_repo):
    """20 polls (20 open tabs) within the cache window must cost one GitHub API call, not 20."""
    fake_github.handler = lambda url, h: FakeResponse(200, COMMITS, {"ETag": '"v1"', "X-RateLimit-Remaining": "4999",
                                                                      "X-RateLimit-Limit": "5000"})
    for _ in range(20):
        assert client.get(f"/api/repos/{polled_repo}/check-updates").status_code == 200
    assert len(fake_github.calls) == 1, f"{len(fake_github.calls)} GitHub calls for 20 polls"


@pytest.mark.issue("DEV-07")
@pytest.mark.journey("Live GitHub updates")
def test_revalidation_uses_etag(client, fake_github, polled_repo, monkeypatch):
    """After the cache expires the next poll is a conditional request (304s don't use quota)."""
    import api.sync_manager as sm
    monkeypatch.setattr(sm, "UPDATE_CHECK_TTL", 0, raising=False)
    sent = []

    def handler(url, headers):
        sent.append(dict(headers))
        if headers.get("If-None-Match") == '"v1"':
            return FakeResponse(304, None, {"X-RateLimit-Remaining": "4998"}, text="")
        return FakeResponse(200, COMMITS, {"ETag": '"v1"', "X-RateLimit-Remaining": "4999"})
    fake_github.handler = handler
    client.get(f"/api/repos/{polled_repo}/check-updates")
    client.get(f"/api/repos/{polled_repo}/check-updates")
    assert len(sent) == 2 and sent[1].get("If-None-Match") == '"v1"'


@pytest.mark.issue("DEV-07")
@pytest.mark.journey("Live GitHub updates")
def test_polling_pauses_when_quota_is_low(client, fake_github, polled_repo, monkeypatch):
    """With only a few requests left, background polling stops so 'Verify & Add' still works."""
    import api.sync_manager as sm
    monkeypatch.setattr(sm, "UPDATE_CHECK_TTL", 0, raising=False)
    fake_github.handler = lambda url, h: FakeResponse(200, COMMITS, {
        "X-RateLimit-Remaining": "3", "X-RateLimit-Limit": "60", "X-RateLimit-Reset": str(int(time.time()) + 600)})
    client.get(f"/api/repos/{polled_repo}/check-updates")
    body = client.get(f"/api/repos/{polled_repo}/check-updates").json()
    assert len(fake_github.calls) == 1
    assert body.get("check_error") == "GITHUB_RATE_LIMIT"


# ------------------------------------------------------------------ DEV-08 / DEV-11
@pytest.mark.issue("DEV-08")
@pytest.mark.journey("Deploy & health checks")
def test_ready_fails_with_placeholder_api_key(client, monkeypatch):
    """A pod deployed with the placeholder secret (AIzaSy...) must not be marked ready."""
    import rag.llm as llm
    monkeypatch.setattr(llm, "GEMINI_API_KEY", "AIzaSy...")
    try:
        import devops.runtime as rt
        monkeypatch.setattr(rt, "LLM_PROVIDER", "gemini")
    except ImportError:
        pass
    r = client.get("/api/health/ready")
    assert r.status_code == 503, r.text
    assert r.json()["checks"]["llm"]["ok"] is False
    assert client.get("/api/health").json()["status"] != "ok"


@pytest.mark.issue("DEV-08")
@pytest.mark.journey("Deploy & health checks")
def test_ready_fails_when_data_volume_is_not_writable(client, monkeypatch, tmp_path):
    """A read-only or missing data volume is caught by readiness, not by the first user."""
    blocker = tmp_path / "file"
    blocker.write_text("x")
    import devops.runtime as rt
    monkeypatch.setattr(rt, "DATA_DIR", blocker / "data")
    r = client.get("/api/health/ready")
    assert r.status_code == 503 and r.json()["checks"]["data_volume"]["ok"] is False


@pytest.mark.issue("DEV-08")
@pytest.mark.journey("Deploy & health checks")
def test_liveness_and_readiness_are_separate(client):
    """Liveness only says the process is up; readiness checks dependencies."""
    assert client.get("/api/health/live").status_code == 200
    r = client.get("/api/health/ready")
    assert r.status_code == 200, r.text  # mock LLM + writable temp data dir
    assert {"data_volume", "llm", "indexes"} <= set(r.json()["checks"])


@pytest.mark.issue("DEV-09")
@pytest.mark.journey("Deploy & health checks")
def test_vector_store_outage_is_a_clear_503(client, make_repo, monkeypatch):
    """If ChromaDB / the index cannot be opened the user gets 'index unavailable', not a 500."""
    pytest.importorskip("chromadb")
    import rag.retriever as rr
    make_repo("me__app")
    rr.get_index.cache_clear()

    def broken(slug):
        raise RuntimeError("chromadb: could not connect to tenant default_tenant")  # what Chroma raises
    monkeypatch.setattr(rr, "RepoIndex", broken)
    r = client.post("/api/ask", json={"repo": "me__app", "question": "Why is this here?"})
    assert r.status_code == 503, r.text
    assert r.json()["detail"]["code"] == "VECTOR_DB_UNAVAILABLE"


@pytest.mark.issue("DEV-11")
@pytest.mark.journey("Deploy & health checks")
def test_version_endpoint_exposes_build_and_features(client):
    """The UI can compare its build with the backend's to detect a half-finished deploy."""
    r = client.get("/api/version")
    assert r.status_code == 200
    body = r.json()
    assert body["git_sha"] and "features" in body and "errors.v2" in body["features"]


# ------------------------------------------------------------------ DEV-09 index cache
@pytest.mark.issue("DEV-09")
@pytest.mark.journey("Deploy & health checks")
def test_index_cache_reloads_when_files_change(tmp_path):
    """Another pod ingested or synced the repo: this pod must serve the new index, not its stale copy."""
    from rag.index_cache import SignatureCache
    d = tmp_path / "me__app"
    d.mkdir()
    (d / "docs.jsonl").write_text("{}\n")
    (d / "stats.json").write_text("{}")
    loads = []
    cache = SignatureCache(lambda slug: loads.append(slug) or len(loads), lambda: tmp_path)
    assert cache.get("me__app") == 1 and cache.get("me__app") == 1
    time.sleep(0.01)
    (d / "docs.jsonl").write_text("{}\n{}\n")  # written by another replica
    assert cache.get("me__app") == 2
    assert len(loads) == 2


# ------------------------------------------------------------------ DEV-17 sync
@pytest.mark.issue("DEV-17")
@pytest.mark.journey("Live GitHub updates")
def test_syncing_the_same_push_twice_counts_it_once(client, make_repo, monkeypatch, fake_github):
    """Two tabs clicking 'Refresh & Sync' for the same push must add the commit once."""
    slug = make_repo("me__app", n_commits=2)
    import api.sync_manager as sm

    def stub_index(_slug):
        return types.SimpleNamespace(stats={"github": "me/app"}, docs={},
                                     collection=types.SimpleNamespace(add=lambda **k: None))
    stub_index.cache_clear = lambda: None
    monkeypatch.setattr(sm, "get_index", stub_index)
    pending = {"has_updates": True, "slug": slug, "commit": {"sha": "abcdef1234", "message": "Fix login",
                                                             "author": "Dev", "date": "2026-11-01T10:00:00Z"}}
    fake_github.handler = lambda url, h: FakeResponse(404, {"message": "no"})
    for _ in range(2):  # second tab still shows the banner
        sm.PENDING_UPDATES[slug] = json.loads(json.dumps(pending))
        assert client.post(f"/api/repos/{slug}/sync").status_code == 200
    stats = json.loads((INDEX_DIR / slug / "stats.json").read_text())
    docs = (INDEX_DIR / slug / "docs.jsonl").read_text().splitlines()
    assert stats["counts"]["commit"] == 3, stats
    assert sum('"commit:abcdef1234"' in line for line in docs) == 1
    assert not list((INDEX_DIR / slug).glob("*.tmp")), "temporary files left behind"
    assert all(json.loads(line) for line in docs if line.strip())


# ------------------------------------------------------------------ DEV-12
@pytest.mark.issue("DEV-12")
@pytest.mark.journey("CI pipeline & dependencies")
def test_ci_and_production_requirements_do_not_drift():
    """What CI tests must match what the production image installs."""
    from devops import dependency_doctor as dd
    errors = [f for f in dd.check_drift(dd.parse_requirements(dd.BACKEND / "requirements.txt"),
                                        dd.parse_requirements(dd.BACKEND / "requirements-ci.txt"))
              if f["level"] == "error"]
    assert not errors, [e["title"] for e in errors]


@pytest.mark.issue("DEV-12")
@pytest.mark.journey("CI pipeline & dependencies")
def test_ci_requirements_cover_what_tests_import():
    """A fresh CI runner can import everything the tested modules need."""
    from devops import dependency_doctor as dd
    missing = dd.check_missing(dd.parse_requirements(dd.BACKEND / "requirements-ci.txt"))
    assert not missing, [m["title"] for m in missing]


@pytest.mark.issue("DEV-12")
@pytest.mark.journey("CI pipeline & dependencies")
def test_one_python_version_across_dockerfile_and_ci():
    """Dockerfile and every workflow use the same Python version."""
    from devops import dependency_doctor as dd
    errors = [f for f in dd.check_python_versions() if f["level"] == "error"]
    assert not errors, [e["detail"] for e in errors]
