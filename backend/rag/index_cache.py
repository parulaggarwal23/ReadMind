"""Index cache that notices when the index on disk changed (DEV-09).

The old `@lru_cache get_index` kept each repo's index in memory forever. With 2–6 backend replicas
(k8s HPA) sharing one data volume, a repo ingested, synced or deleted through one pod stayed stale or
404 on the others until they restarted — the user saw counts and answers change depending on which pod
the load balancer picked. This cache keys every entry on the files' modification times and sizes, so
every replica reloads as soon as the files change, with no cross-pod messaging.
"""
from __future__ import annotations

import os
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Callable

WATCHED_FILES = ("docs.jsonl", "stats.json", "graph.json")


def signature(index_dir: Path) -> tuple:
    """(mtime_ns, size) of the files that define an index; changes whenever ingestion or sync writes."""
    sig = []
    for name in WATCHED_FILES:
        try:
            st = os.stat(index_dir / name)
            sig.append((name, st.st_mtime_ns, st.st_size))
        except FileNotFoundError:
            sig.append((name, None, None))
    return tuple(sig)


class SignatureCache:
    def __init__(self, loader: Callable[[str], object], index_root: Callable[[], Path], maxsize: int = 8):
        self._loader, self._root, self._maxsize = loader, index_root, maxsize
        self._items: "OrderedDict[str, tuple[tuple, object]]" = OrderedDict()
        self._lock = threading.Lock()
        self.loads = 0  # how many times an index was (re)built — used by tests and the DevOps tab

    def get(self, slug: str):
        sig = signature(self._root() / slug)
        with self._lock:
            hit = self._items.get(slug)
            if hit and hit[0] == sig:
                self._items.move_to_end(slug)
                return hit[1]
        obj = self._loader(slug)          # outside the lock: building an index can take seconds
        with self._lock:
            self.loads += 1
            self._items[slug] = (sig, obj)
            self._items.move_to_end(slug)
            while len(self._items) > self._maxsize:
                self._items.popitem(last=False)
        return obj

    def cache_clear(self) -> None:
        with self._lock:
            self._items.clear()

    def cached_slugs(self) -> list[str]:
        with self._lock:
            return list(self._items)


def list_indexed(index_dir: Path) -> list[dict]:
    """stats.json of every indexed repo (no chromadb needed)."""
    import json
    out = []
    for d in sorted(index_dir.iterdir()) if index_dir.exists() else []:
        if (d / "stats.json").exists():
            try:
                out.append(json.loads((d / "stats.json").read_text(encoding="utf-8")))
            except ValueError:
                continue  # half-written file from an old non-atomic write; skip instead of failing /api/repos
    return out
