"""Git Sync & Change Detection Manager for Live DevOps Continuous Ingestion.

Handles:
- Checking GitHub remote for new commits/PRs
- Simulating push events for live demonstration
- Real-time Webhook event reception
- Syncing & incremental ingestion into Knowledge Base (docs.jsonl, stats.json, ChromaDB)
"""
import datetime
import hashlib
import json
import random
import time
from pathlib import Path
from typing import Any, Dict

import os
import threading
from contextlib import contextmanager

from config import INDEX_DIR, RAW_DIR
from devops import github_client
from rag.embeddings import embed_query


def get_index(slug: str):
    """Lazy import: keeps chromadb out of light environments (CI unit tests)."""
    from rag.retriever import get_index as _get_index
    return _get_index(slug)


def _clear_index_cache() -> None:
    try:
        from rag.retriever import get_index as _get_index
        _get_index.cache_clear()
    except ImportError:
        pass

UPDATE_CHECK_TTL = int(os.getenv("UPDATE_CHECK_TTL", "60"))
_SYNC_LOCKS: Dict[str, threading.Lock] = {}
_SYNC_LOCKS_GUARD = threading.Lock()


@contextmanager
def repo_write_lock(slug: str):
    """DEV-17: one writer per repository. The in-process lock covers concurrent requests in one pod;
    the flock on a lock file covers several pods writing to the same shared volume."""
    with _SYNC_LOCKS_GUARD:
        lock = _SYNC_LOCKS.setdefault(slug, threading.Lock())
    with lock:
        lock_file = INDEX_DIR / slug / ".write.lock"
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_file, "a+") as fh:
            try:
                import fcntl
                fcntl.flock(fh, fcntl.LOCK_EX)
            except (ImportError, OSError):  # Windows / filesystems without flock
                pass
            yield


def atomic_write_text(path: Path, text: str) -> None:
    """Write to a temp file then rename: a crash mid-write can no longer truncate docs.jsonl."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# In-memory store for pending repo updates: slug -> { has_updates, commit }
PENDING_UPDATES: Dict[str, Dict[str, Any]] = {}

# Baseline remote SHA recorded when repository was first inspected in this session.
BASE_SEEN_REMOTE_SHA: Dict[str, str] = {}

# Set of SHAs that have either been seen at startup or dismissed by user
DISMISSED_SHAS: set = set()

SIMULATED_MESSAGES = [
    "feat(auth): rotate JWT session tokens and enforce strict PKCE validation",
    "fix(security): sanitize compartment buffers and mitigate memory leak",
    "refactor(pipeline): optimize RAG retrieval latency and cache graph queries",
    "feat(monitoring): add OpenTelemetry tracing spans to query router",
    "feat(api): add continuous change-detection webhook listener",
]


def get_latest_indexed_commit_sha(slug: str) -> str:
    """Find the SHA of the most recent commit in the repository index."""
    try:
        idx = get_index(slug)
        for doc in idx.docs.values():
            if doc.get("type") == "commit":
                return doc.get("id", "").replace("commit:", "")
    except Exception:
        pass
    return ""


def check_repo_updates(slug: str) -> Dict[str, Any]:
    """Check if the repository has new pending commits or GitHub changes.
    Only returns has_updates=True if an update occurred AFTER monitoring started.
    """
    # 1. Return pending update if one has been triggered (via simulate or webhook)
    if slug in PENDING_UPDATES and PENDING_UPDATES[slug].get("has_updates"):
        pending_sha = PENDING_UPDATES[slug].get("commit", {}).get("sha", "")
        if pending_sha and pending_sha in DISMISSED_SHAS:
            PENDING_UPDATES.pop(slug, None)
        else:
            return PENDING_UPDATES[slug]

    # 2. Check remote GitHub API for fresh commits.
    # DEV-07: every open browser tab polled this every 12 s and each poll was a real GitHub call
    # (300 calls/hour/tab; the unauthenticated limit is 60/hour). Now: one cached call per repo per
    # UPDATE_CHECK_TTL seconds for all users, ETag revalidation, and polling pauses when quota is low.
    try:
        idx = get_index(slug)
        repo_gh = idx.stats.get("github")
    except Exception:
        repo_gh = None
    if not repo_gh and "__" in slug:
        repo_gh = slug.replace("__", "/")
    if repo_gh:
        r = github_client.get(f"/repos/{repo_gh}/commits?per_page=1", ttl=UPDATE_CHECK_TTL, polling=True)
        if not r.ok:
            return {"has_updates": False, "slug": slug, "check_error": r.error_code,
                    "message": r.message, "retry_after": r.retry_after_s}
        data = r.data
        if data and isinstance(data, list) and len(data) > 0:
            remote_sha = data[0].get("sha", "")[:10]

            # On initial load/refresh, establish this remote_sha as the baseline.
            # Do NOT show a notification on initial startup.
            if slug not in BASE_SEEN_REMOTE_SHA:
                BASE_SEEN_REMOTE_SHA[slug] = remote_sha
                DISMISSED_SHAS.add(remote_sha)
                return {"has_updates": False, "slug": slug}

            if remote_sha in DISMISSED_SHAS or remote_sha == BASE_SEEN_REMOTE_SHA.get(slug):
                return {"has_updates": False, "slug": slug}

            commit_info = {
                "sha": remote_sha,
                "message": data[0].get("commit", {}).get("message", "Update repository")[:100],
                "author": data[0].get("commit", {}).get("author", {}).get("name", "Developer"),
                "date": data[0].get("commit", {}).get("author", {}).get("date", datetime.datetime.now(datetime.timezone.utc).isoformat()),
                "url": data[0].get("html_url", "")
            }
            PENDING_UPDATES[slug] = {
                "has_updates": True,
                "slug": slug,
                "commit": commit_info,
                "source": "github_remote"
            }
            return PENDING_UPDATES[slug]

    return {"has_updates": False, "slug": slug}


def dismiss_repo_update(slug: str) -> Dict[str, Any]:
    """Dismiss the pending notification and advance baseline so it doesn't re-trigger."""
    update = PENDING_UPDATES.pop(slug, None)
    if update and "commit" in update:
        sha = update["commit"].get("sha", "")
        if sha:
            DISMISSED_SHAS.add(sha)
            BASE_SEEN_REMOTE_SHA[slug] = sha
    return {"status": "dismissed", "slug": slug}


def simulate_github_push(slug: str, message: str = None, author: str = "Parul Aggarwal") -> Dict[str, Any]:
    """Simulate a team member pushing a commit to GitHub to test live sync and notifications."""
    sha = hashlib.sha1(f"{slug}{time.time()}".encode()).hexdigest()[:10]
    msg = message or random.choice(SIMULATED_MESSAGES)
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    repo_gh = slug.replace("__", "/")

    commit_data = {
        "sha": sha,
        "message": msg,
        "author": author,
        "date": now_iso,
        "url": f"https://github.com/{repo_gh}/commit/{sha}"
    }

    PENDING_UPDATES[slug] = {
        "has_updates": True,
        "slug": slug,
        "commit": commit_data,
        "source": "simulated_push"
    }

    return PENDING_UPDATES[slug]


def sync_repo_updates(slug: str) -> Dict[str, Any]:
    """Apply pending GitHub updates into the repository index, increment stats, and update ChromaDB."""
    update_info = PENDING_UPDATES.get(slug)
    if not update_info or not update_info.get("has_updates"):
        check = check_repo_updates(slug)
        if check.get("has_updates"):
            update_info = check
        else:
            return {"status": "up_to_date", "message": "Repository is already synchronized with latest GitHub commits."}

    commit = update_info["commit"]
    sha = commit["sha"]
    msg = commit["message"]
    author = commit["author"]
    date_iso = commit["date"]
    url = commit.get("url", f"https://github.com/{slug.replace('__', '/')}/commit/{sha}")

    # Fetch real files changed and diff patch from GitHub API if accessible
    repo_gh = slug.replace("__", "/")
    files_changed = []
    diff_excerpt = ""
    try:
        c_resp = github_client.get(f"/repos/{repo_gh}/commits/{sha}", timeout=5)
        if c_resp.status == 200 and isinstance(c_resp.data, dict):
            c_data = c_resp.data
            raw_files = c_data.get("files", [])
            files_changed = [f.get("filename") for f in raw_files if f.get("filename")][:10]
            patches = [f.get("patch", "") for f in raw_files if f.get("patch")]
            if patches:
                diff_excerpt = "\n\nDiff excerpt:\n" + "\n".join(patches[:3])[:800]
    except Exception:
        pass

    if not files_changed:
        files_changed = ["README.md"]

    doc_id = f"commit:{sha}"
    doc_text = f"Commit {sha} by {author} on {date_iso[:10]}\n\n{msg}\n\nFiles changed: {', '.join(files_changed)}{diff_excerpt}"

    new_doc = {
        "id": doc_id,
        "type": "commit",
        "title": msg,
        "date": date_iso,
        "files": files_changed,
        "url": url,
        "text": doc_text
    }

    with repo_write_lock(slug):
        result = _apply_commit(slug, sha, msg, author, date_iso, files_changed, diff_excerpt, new_doc, doc_text)
    return result


def _apply_commit(slug, sha, msg, author, date_iso, files_changed, diff_excerpt, new_doc, doc_text):
    doc_id = new_doc["id"]
    docs_file = INDEX_DIR / slug / "docs.jsonl"
    # DEV-17: two tabs (or two users) clicking "Sync" for the same push used to add the commit twice,
    # double-count stats and (because the read-modify-write was not atomic) could truncate docs.jsonl.
    if docs_file.exists() and f'"id": "{doc_id}"' in docs_file.read_text(encoding="utf-8"):
        PENDING_UPDATES.pop(slug, None)
        DISMISSED_SHAS.add(sha)
        BASE_SEEN_REMOTE_SHA[slug] = sha
        return {"status": "up_to_date", "message": f"Commit {sha} is already in the Knowledge Base."}

    # 1. Prepend to docs.jsonl (new commit added to top, ALL historical documents preserved)
    if docs_file.exists():
        existing_content = docs_file.read_text(encoding="utf-8")
        atomic_write_text(docs_file, json.dumps(new_doc, ensure_ascii=False) + "\n" + existing_content)

    # 2. Append to raw/commits.json (ALL historical commits preserved)
    raw_commits_file = RAW_DIR / slug / "commits.json"
    if raw_commits_file.exists():
        try:
            commits_list = json.loads(raw_commits_file.read_text(encoding="utf-8"))
            commits_list.insert(0, {
                "sha": sha,
                "message": msg,
                "author": author,
                "date": date_iso,
                "is_merge": False,
                "files": [{"path": f, "change": "MODIFIED"} for f in files_changed],
                "diff": diff_excerpt.strip() or msg
            })
            atomic_write_text(raw_commits_file, json.dumps(commits_list, ensure_ascii=False))
        except Exception:
            pass

    # 3. Update stats.json
    stats_file = INDEX_DIR / slug / "stats.json"
    updated_stats = {}
    if stats_file.exists():
        try:
            stats = json.loads(stats_file.read_text(encoding="utf-8"))
            stats["counts"]["commit"] = stats["counts"].get("commit", 0) + 1
            stats["total"] = stats.get("total", 0) + 1
            stats["indexed_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
            atomic_write_text(stats_file, json.dumps(stats, indent=2))
            updated_stats = stats
        except Exception:
            pass

    # 4. Add to Chroma collection and clear in-memory LRU cache
    try:
        idx = get_index(slug)
        emb = embed_query(doc_text)
        idx.collection.add(
            ids=[doc_id],
            embeddings=[emb],
            metadatas=[{"type": "commit"}],
            documents=[doc_text]
        )
    except Exception:
        pass

    # Clear cached index so the next call loads both old and new commits seamlessly
    _clear_index_cache()

    # Clear pending status and advance baseline remote SHA
    PENDING_UPDATES.pop(slug, None)
    if sha:
        DISMISSED_SHAS.add(sha)
        BASE_SEEN_REMOTE_SHA[slug] = sha

    return {
        "status": "success",
        "message": f"Successfully synced commit {sha}: '{msg}' into Knowledge Base",
        "synced_commit": new_doc,
        "stats": updated_stats
    }
