"""DEV-01 (delete path traversal) and DEV-04 (unsigned webhooks)."""
import hashlib
import hmac
import json

import pytest

from config import DATA_DIR, INDEX_DIR, RAW_DIR


@pytest.mark.issue("DEV-01")
@pytest.mark.journey("Delete a repository")
@pytest.mark.parametrize("evil", ["%2E%2E", "..%2F..", "%2E%2E%2Findex", "me__app%2F..%2F.."])
def test_delete_cannot_escape_data_directory(client, make_repo, evil):
    """A crafted repo id in DELETE /api/repos/{id} must never delete data outside that repository."""
    make_repo("me__app")
    make_repo("other__repo")
    r = client.delete(f"/api/repos/{evil}")
    assert r.status_code in (400, 404), f"crafted id accepted: {r.status_code} {r.text}"
    assert DATA_DIR.exists() and INDEX_DIR.exists() and RAW_DIR.exists(), "data directory was deleted"
    assert (INDEX_DIR / "me__app" / "docs.jsonl").exists() and (INDEX_DIR / "other__repo" / "docs.jsonl").exists()


@pytest.mark.issue("DEV-01")
@pytest.mark.journey("Delete a repository")
def test_delete_unknown_repo_is_404_and_known_repo_is_removed(client, make_repo):
    """Deleting a repo that does not exist says so; deleting a real one removes only that repo."""
    make_repo("me__app")
    make_repo("keep__me")
    assert client.delete("/api/repos/nobody__nothing").status_code == 404
    assert client.delete("/api/repos/me__app").status_code == 200
    assert not (INDEX_DIR / "me__app").exists()
    assert (INDEX_DIR / "keep__me" / "docs.jsonl").exists()


@pytest.mark.issue("DEV-01")
@pytest.mark.journey("Delete a repository")
def test_other_repo_endpoints_reject_crafted_ids(client, fake_github):
    """Every endpoint that takes a repo id in the path validates it (sync, updates, samples)."""
    for method, path in [("post", "/api/repos/%2E%2E/sync"), ("get", "/api/repos/%2E%2E/check-updates"),
                         ("get", "/api/repos/%2E%2E/sample-chunks")]:
        r = getattr(client, method)(path)
        assert r.status_code == 400, f"{path} -> {r.status_code}"


def _sign(secret, body):
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


PUSH = {"repository": {"full_name": "me/app"},
        "head_commit": {"message": "Rotate keys", "author": {"name": "Mallory"}}}


@pytest.mark.issue("DEV-04")
@pytest.mark.journey("Live GitHub updates")
def test_unsigned_webhook_is_rejected(client, monkeypatch, fake_github):
    """A forged push event without GitHub's signature must not create an update banner."""
    from api import sync_manager
    sync_manager.PENDING_UPDATES.clear()
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "s3cret")
    r = client.post("/api/webhook/github", json=PUSH, headers={"X-GitHub-Event": "push"})
    assert r.status_code == 401
    r = client.post("/api/webhook/github", content=json.dumps(PUSH),
                    headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": _sign("wrong", json.dumps(PUSH).encode()),
                             "Content-Type": "application/json"})
    assert r.status_code == 401
    assert client.get("/api/repos/me__app/check-updates").json().get("has_updates") is not True


@pytest.mark.issue("DEV-04")
@pytest.mark.journey("Live GitHub updates")
def test_signed_webhook_is_accepted(client, monkeypatch, fake_github):
    """A correctly signed push from GitHub still produces the live update banner."""
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "s3cret")
    body = json.dumps(PUSH).encode()
    r = client.post("/api/webhook/github", content=body,
                    headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": _sign("s3cret", body),
                             "Content-Type": "application/json"})
    assert r.status_code == 200
    assert client.get("/api/repos/me__app/check-updates").json().get("has_updates") is True


@pytest.mark.issue("DEV-04")
@pytest.mark.journey("Live GitHub updates")
def test_webhook_disabled_without_secret(client, monkeypatch):
    """With no secret configured the webhook refuses everything instead of trusting everyone."""
    monkeypatch.delenv("GITHUB_WEBHOOK_SECRET", raising=False)
    r = client.post("/api/webhook/github", json=PUSH, headers={"X-GitHub-Event": "push"})
    assert r.status_code == 503
