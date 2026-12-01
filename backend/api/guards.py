"""Input and request guards for the web API.

DEV-01  Repo slugs come from the URL and are used to build filesystem paths. `DELETE /api/repos/%2E%2E`
        used to resolve to DATA_DIR itself and delete every repository's index and raw data.
DEV-04  The GitHub webhook accepted any JSON. Now it requires GitHub's HMAC signature.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
from pathlib import Path

from fastapi import HTTPException

SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}__[A-Za-z0-9_.-]{1,100}$")
REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}$")


def safe_slug(slug: str) -> str:
    """Accept only 'owner__name' slugs that cannot escape the data directories."""
    if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug) or ".." in slug or slug.endswith("."):
        raise HTTPException(400, {"code": "INVALID_REPO", "message": f"'{slug}' is not a valid repository id.",
                                  "hint": "Repository ids look like owner__name, e.g. facebook__react."})
    return slug


def safe_repo(repo: str) -> str:
    repo = (repo or "").strip().strip("/")
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not REPO_RE.fullmatch(repo) or ".." in repo:
        raise HTTPException(400, {"code": "INVALID_REPO", "message": f"'{repo}' is not a valid GitHub repository.",
                                  "hint": "Use owner/name, e.g. facebook/react."})
    return repo


def child_path(root: Path, slug: str) -> Path:
    """root/slug, guaranteed to stay inside root (defence in depth on top of safe_slug)."""
    root = root.resolve()
    p = (root / safe_slug(slug)).resolve()
    if p.parent != root:
        raise HTTPException(400, {"code": "INVALID_REPO", "message": "Repository id escapes the data directory."})
    return p


def webhook_secret() -> str:
    return os.getenv("GITHUB_WEBHOOK_SECRET", "")


def verify_github_signature(body: bytes, signature_header: str | None, secret: str | None = None) -> None:
    secret = webhook_secret() if secret is None else secret
    if not secret:
        raise HTTPException(503, {"code": "WEBHOOK_DISABLED",
                                  "message": "Webhook is disabled: GITHUB_WEBHOOK_SECRET is not configured.",
                                  "hint": "Set the same secret in .env and in the GitHub webhook settings."})
    if not signature_header or not signature_header.startswith("sha256="):
        raise HTTPException(401, {"code": "WEBHOOK_UNSIGNED", "message": "Missing X-Hub-Signature-256 header."})
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature_header):
        raise HTTPException(401, {"code": "WEBHOOK_BAD_SIGNATURE", "message": "Webhook signature does not match."})
