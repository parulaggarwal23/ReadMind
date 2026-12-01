"""Create a tiny but real indexed repository for end-to-end tests and demos (no network, no API keys).

    DATA_DIR=/tmp/readmind-e2e EMBED_MODEL=hash python -m devops.seed_demo_data

Builds demo__shop with code, commits, an issue and a PR through the normal ingestion code
(build_documents -> build_index), so retrieval, citations and the evidence drawer all work for real.
"""
from __future__ import annotations

import os
import sys

os.environ.setdefault("EMBED_MODEL", "hash")

from config import INDEX_DIR  # noqa: E402
from ingestion.build_index import build_documents, build_index  # noqa: E402
from ingestion.link_graph import build_graph  # noqa: E402

OWNER, NAME = "demo", "shop"
SLUG = f"{OWNER}__{NAME}"

COMMITS = [
    {"sha": "a1" * 20, "message": "Rotate session id on login (fixes #5)", "date": "2025-03-02T10:00:00",
     "author": "asha", "diff": "+    session.rotate()", "files": [{"path": "auth/session.py"}]},
    {"sha": "b2" * 20, "message": "Add retry with backoff to payment client (#9)", "date": "2025-04-11T09:30:00",
     "author": "ravi", "diff": "+    for attempt in range(3):", "files": [{"path": "payments/client.py"}]},
]
ISSUES = [
    {"number": 5, "title": "Session fixation after login", "state": "closed", "labels": ["security"],
     "created_at": "2025-03-01T08:00:00", "author": "sec-team", "url": f"https://github.com/{OWNER}/{NAME}/issues/5",
     "body": "An attacker can set a session id before login and reuse it afterwards.", "comments": []},
]
PRS = [
    {"number": 9, "title": "Retry payment calls on 503", "state": "merged", "labels": [], "author": "ravi",
     "created_at": "2025-04-10T12:00:00", "merged_at": "2025-04-11T09:30:00", "url": f"https://github.com/{OWNER}/{NAME}/pull/9",
     "body": "Payment provider returns 503 under load; retry three times with exponential backoff.",
     "discussion": [{"author": "asha", "body": "Please cap the retries so a provider outage cannot pile up requests."}],
     "reviews": [], "review_comments": [], "commits": ["b2" * 20], "files": ["payments/client.py"]},
]
CODE = [
    {"id": "code:auth/session.py:1-20", "type": "code", "path": "auth/session.py", "start": 1, "end": 20,
     "symbol": "def login", "text": "File: auth/session.py\ndef login(user, session):\n    session.rotate()  # new id after login\n    session.user = user"},
    {"id": "code:payments/client.py:1-30", "type": "code", "path": "payments/client.py", "start": 1, "end": 30,
     "symbol": "def charge", "text": "File: payments/client.py\ndef charge(amount):\n    for attempt in range(3):\n        try:\n            return api.charge(amount)\n        except Unavailable:\n            sleep(2 ** attempt)"},
]


def main() -> int:
    if (INDEX_DIR / SLUG / "stats.json").exists() and "--force" not in sys.argv:
        print(f"{SLUG} already seeded in {INDEX_DIR}")
        return 0
    docs = build_documents(COMMITS, ISSUES, PRS, CODE, [], OWNER, NAME)
    graph = build_graph(COMMITS, ISSUES, PRS, CODE, OWNER, NAME)
    stats = build_index(SLUG, OWNER, NAME, docs, graph)
    print(f"seeded {SLUG}: {stats.get('counts')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
