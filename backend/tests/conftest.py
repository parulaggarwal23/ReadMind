import os
import sys
import tempfile
from pathlib import Path

# make `import config`, `import rag...` work when running `pytest` from backend/
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("LLM_PROVIDER", "mock")
os.environ.setdefault("EMBED_MODEL", "hash")
# Tests never touch the real data folder (DEV-01 tests delete things on purpose).
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="readmind-test-data-"))
# ...nor the real repos.yaml (ingest/delete tests add and remove entries)
if "REPOS_FILE" not in os.environ:
    import shutil as _shutil
    _repos = Path(tempfile.mkdtemp(prefix="readmind-test-repos-")) / "repos.yaml"
    _shutil.copy(Path(__file__).resolve().parent.parent / "repos.yaml", _repos)
    os.environ["REPOS_FILE"] = str(_repos)
os.environ.setdefault("WARMUP", "false")
os.environ.setdefault("DEVOPS_FAULTS_ENABLED", "true")
os.environ.setdefault("USE_RERANKER", "false")

# JSON report for the DevOps Health tab:  pytest --devops-report=data/devops/backend_tests.json
pytest_plugins = ["devops.pytest_report"]

import json  # noqa: E402

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_devops_state():
    """Fault switches, GitHub caches and LLM counters are process-wide; isolate every test."""
    for mod, fn in (("devops.faults", "reset"), ("devops.github_client", "clear_cache")):
        try:
            getattr(__import__(mod, fromlist=[fn]), fn)()
        except ImportError:
            pass
    yield
    try:
        from devops import faults
        faults.reset()
    except ImportError:
        pass


@pytest.fixture
def client():
    from fastapi.testclient import TestClient
    from api.main import app
    return TestClient(app)


@pytest.fixture
def make_repo():
    """Create a minimal indexed repository on disk (stats.json + docs.jsonl) and return its slug."""
    from config import INDEX_DIR, RAW_DIR

    def _make(slug="me__app", n_commits=1):
        d = INDEX_DIR / slug
        d.mkdir(parents=True, exist_ok=True)
        docs = [{"id": f"commit:{i:010d}", "type": "commit", "title": f"c{i}", "text": f"commit {i}"}
                for i in range(n_commits)]
        (d / "docs.jsonl").write_text("\n".join(json.dumps(x) for x in docs) + "\n", encoding="utf-8")
        (d / "stats.json").write_text(json.dumps({"slug": slug, "github": slug.replace("__", "/"),
                                                  "counts": {"commit": n_commits}, "total": n_commits}),
                                      encoding="utf-8")
        (RAW_DIR / slug).mkdir(parents=True, exist_ok=True)
        (RAW_DIR / slug / "commits.json").write_text("[]", encoding="utf-8")
        return slug
    return _make


class FakeResponse:
    def __init__(self, status=200, data=None, headers=None, text=None):
        self.status_code, self._data = status, data
        self.headers = headers or {}
        self.text = text if text is not None else json.dumps(data)
        self.content = self.text.encode()
        self.ok = 200 <= status < 300

    def json(self):
        if self._data is None:
            raise ValueError("no json")
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"{self.status_code}", response=self)


@pytest.fixture
def fake_github(monkeypatch):
    """Replace requests.get for api.github.com; returns a recorder you can program per test."""
    import requests

    class Recorder:
        def __init__(self):
            self.calls = []
            self.handler = lambda url, headers: FakeResponse(200, {})

    rec = Recorder()
    real_get = requests.get

    def fake_get(url, *a, headers=None, **kw):
        if "api.github.com" in str(url):
            rec.calls.append(url)
            return rec.handler(url, headers or {})
        return real_get(url, *a, headers=headers, **kw)

    monkeypatch.setattr(requests, "get", fake_get)
    return rec
