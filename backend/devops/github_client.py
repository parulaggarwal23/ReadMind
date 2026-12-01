"""One place for every GitHub REST call the web app makes (verify repo, update checks, commit details).

Fixes DEV-03 / DEV-07:
  * records X-RateLimit-* headers so the app knows its remaining quota (shown in /api/health/ready and
    the DevOps tab) and stops polling when the quota is nearly gone instead of failing silently;
  * conditional requests with ETag (a 304 reply does not count against GitHub's rate limit);
  * a short shared cache, so 20 open browser tabs cause one GitHub call, not 20;
  * classifies failures (rate limit vs bad token vs not found vs GitHub down) instead of guessing.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

import requests

from config import GITHUB_TOKEN
from devops import faults

API = "https://api.github.com"
MIN_REMAINING_FOR_POLLING = 10   # keep the last calls for user actions (verify / ingest)


@dataclass
class RateLimit:
    limit: int | None = None
    remaining: int | None = None
    reset_epoch: int | None = None
    authenticated: bool = bool(GITHUB_TOKEN)
    updated_at: float | None = None

    def as_dict(self) -> dict:
        return {"limit": self.limit, "remaining": self.remaining, "reset_epoch": self.reset_epoch,
                "authenticated": self.authenticated, "updated_at": self.updated_at,
                "low": self.low()}

    def low(self) -> bool:
        if self.remaining is None:
            return False
        if self.reset_epoch and time.time() > self.reset_epoch:
            return False  # window has reset
        return self.remaining < MIN_REMAINING_FOR_POLLING


@dataclass
class GHResponse:
    status: int                        # HTTP status, or 0 when GitHub could not be reached
    data: object = None
    error_code: str | None = None      # GITHUB_RATE_LIMIT | GITHUB_AUTH | NOT_FOUND | GITHUB_DOWN | GITHUB_ERROR
    message: str = ""
    retry_after_s: int | None = None
    from_cache: bool = False
    headers: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300 or self.status == 304


rate = RateLimit()
_lock = threading.Lock()
_etag_cache: dict[str, tuple[str, object]] = {}      # url -> (etag, data)
_ttl_cache: dict[str, tuple[float, GHResponse]] = {}  # url -> (expires_at, response)
calls_made = 0                                        # real HTTP calls (used by tests / DevOps tab)


def _headers() -> dict:
    h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if GITHUB_TOKEN:
        h["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    return h


def _record_rate(resp) -> None:
    try:
        rate.limit = int(resp.headers.get("X-RateLimit-Limit", rate.limit or 0)) or rate.limit
        if "X-RateLimit-Remaining" in resp.headers:
            rate.remaining = int(resp.headers["X-RateLimit-Remaining"])
        if "X-RateLimit-Reset" in resp.headers:
            rate.reset_epoch = int(resp.headers["X-RateLimit-Reset"])
        rate.updated_at = time.time()
    except (TypeError, ValueError):
        pass


def classify(status: int, headers: dict, body_text: str = "") -> tuple[str | None, str, int | None]:
    """Map a GitHub HTTP response to (error_code, message, retry_after_seconds)."""
    if 200 <= status < 300 or status == 304:
        return None, "", None
    remaining = headers.get("X-RateLimit-Remaining")
    if status == 429 or (status == 403 and (remaining == "0" or "rate limit" in body_text.lower())):
        reset = headers.get("X-RateLimit-Reset")
        retry = max(0, int(reset) - int(time.time())) if reset and str(reset).isdigit() else \
            int(headers.get("Retry-After", 60))
        when = time.strftime("%H:%M", time.localtime(time.time() + retry))
        hint = "" if GITHUB_TOKEN else " Add a GITHUB_TOKEN to raise the limit from 60 to 5,000 requests/hour."
        return "GITHUB_RATE_LIMIT", f"GitHub API rate limit reached — resets at {when}.{hint}", retry
    if status == 401:
        return "GITHUB_AUTH", "GITHUB_TOKEN is invalid or expired.", None
    if status == 403:
        return "GITHUB_FORBIDDEN", "GitHub refused access (private repository or missing token scope).", None
    if status == 404:
        return "NOT_FOUND", "Not found on GitHub.", None
    return "GITHUB_ERROR", f"GitHub returned HTTP {status}.", None


def get(path: str, *, ttl: float = 0, timeout: float = 10, polling: bool = False) -> GHResponse:
    """GET {API}{path}. `ttl` caches the response for that many seconds across all callers.
    `polling=True` marks background traffic, which is skipped when the quota is nearly gone."""
    global calls_made
    url = path if path.startswith("http") else f"{API}{path}"
    now = time.time()
    with _lock:
        cached = _ttl_cache.get(url)
        if cached and cached[0] > now:
            r = cached[1]
            return GHResponse(r.status, r.data, r.error_code, r.message, r.retry_after_s, True, r.headers)

    if faults.active("github_down"):
        return GHResponse(0, error_code="GITHUB_DOWN", message="GitHub API is unreachable (injected fault).")
    if faults.active("github_rate_limited"):
        reset = int(now) + 15 * 60  # simulated reply only; the real quota tracker is left untouched
        code, msg, retry = classify(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset)})
        return GHResponse(403, error_code=code, message=msg + " (injected)", retry_after_s=retry)

    if polling and rate.low():
        retry = max(0, (rate.reset_epoch or int(now)) - int(now))
        return GHResponse(429, error_code="GITHUB_RATE_LIMIT", retry_after_s=retry,
                          message="Skipped: GitHub quota is nearly exhausted; polling paused until reset.")

    headers = _headers()
    etag_entry = _etag_cache.get(url)
    if etag_entry:
        headers["If-None-Match"] = etag_entry[0]
    try:
        calls_made += 1
        resp = requests.get(url, headers=headers, timeout=timeout)
    except requests.RequestException as e:
        return GHResponse(0, error_code="GITHUB_DOWN", message=f"GitHub API is unreachable: {type(e).__name__}")

    _record_rate(resp)
    hdrs = dict(resp.headers)
    if resp.status_code == 304 and etag_entry:
        out = GHResponse(200, etag_entry[1], headers=hdrs)
    else:
        code, msg, retry = classify(resp.status_code, hdrs, resp.text[:300] if resp.status_code >= 400 else "")
        data = None
        if resp.status_code < 300:
            try:
                data = resp.json()
            except ValueError:
                data = None
            if resp.headers.get("ETag"):
                _etag_cache[url] = (resp.headers["ETag"], data)
        out = GHResponse(resp.status_code, data, code, msg, retry, headers=hdrs)

    if ttl > 0 and (out.ok or out.error_code in ("GITHUB_RATE_LIMIT", "NOT_FOUND")):
        with _lock:
            _ttl_cache[url] = (now + ttl, out)
    return out


def clear_cache(reset_rate: bool = True) -> None:
    global calls_made
    with _lock:
        _ttl_cache.clear()
        _etag_cache.clear()
    calls_made = 0
    if reset_rate:
        rate.limit = rate.remaining = rate.reset_epoch = rate.updated_at = None
