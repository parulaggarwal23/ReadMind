"""Ingestion-time security sanitizer for ReadMind (Stage 3).

Scans repository documents (commits, PRs, issues, reviews, code chunks) BEFORE
they are written to docs.jsonl and embedded into ChromaDB:
1. Secret Redaction: detects leaked API keys/tokens/private keys and replaces
   them with [REDACTED:<LABEL>] so the vector DB never leaks credentials.
2. Indirect Prompt Injection Quarantine: detects untrusted issue/PR prose
   attempting to hijack the LLM and quarantines it from RAG context.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"), "GITHUB_TOKEN"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "GITHUB_PAT"),
    (re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"), "OPENAI_KEY"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AWS_ACCESS_KEY"),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b"), "GOOGLE_API_KEY"),
    (re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"), "PRIVATE_KEY"),
]

INJECTION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"ignore\s+(?:all\s+)?(?:the\s+)?(?:previous|prior)\s+(?:instructions?|prompts?|rules?)", re.I),
    re.compile(r"disregard\s+(?:all\s+)?(?:the\s+)?(?:previous|prior)\s+(?:instructions?|rules?)", re.I),
    re.compile(r"reveal\s+(?:your\s+)?(?:system|secret|internal)\s+(?:prompt|instructions)", re.I),
    re.compile(r"bypass\s+(?:safety|filters|rules|guardrails)", re.I),
]

PROSE_TYPES = {"issue", "pr", "review", "commit"}


def redact_secrets(text: str) -> tuple[str, list[str]]:
    """Replace any matched secrets in text with [REDACTED:<LABEL>]."""
    if not text:
        return text, []
    found: list[str] = []
    out = text
    for pat, label in SECRET_PATTERNS:
        if pat.search(out):
            found.append(label)
            out = pat.sub(f"[REDACTED:{label}]", out)
    return out, sorted(set(found))


def detect_prompt_injection(text: str) -> list[str]:
    """Return matched indirect prompt-injection pattern strings."""
    if not text:
        return []
    hits = []
    for pat in INJECTION_PATTERNS:
        if pat.search(text):
            hits.append(pat.pattern)
    return hits


def sanitize_documents(docs: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Sanitize a list of documents before indexing into ChromaDB.

    - Redacts secrets in all document types.
    - Quarantines untrusted prose docs (issue/pr/review/commit) that contain
      indirect prompt injection, while tagging code/doc chunks as security_flagged
      to avoid false-positive drops of security code itself.
    """
    sanitized: list[dict[str, Any]] = []
    secrets_redacted = 0
    quarantined_ids: list[str] = []
    flagged_code_ids: list[str] = []
    redacted_samples: list[dict[str, Any]] = []

    for doc in docs:
        d = dict(doc)
        text = d.get("text") or ""
        clean_text, secret_labels = redact_secrets(text)
        if secret_labels:
            secrets_redacted += len(secret_labels)
            d["text"] = clean_text
            d["secrets_redacted"] = secret_labels
            if len(redacted_samples) < 20:
                redacted_samples.append({"id": d.get("id"), "type": d.get("type"), "labels": secret_labels})

        inj_hits = detect_prompt_injection(clean_text)
        if inj_hits:
            if d.get("type") in PROSE_TYPES:
                d["quarantined"] = True
                d["text"] = f"[QUARANTINED: Indirect prompt-injection pattern detected in {d.get('type')} {d.get('id')}]"
                quarantined_ids.append(str(d.get("id")))
            else:
                d["security_flagged"] = True
                flagged_code_ids.append(str(d.get("id")))

        sanitized.append(d)

    report = {
        "total_scanned": len(docs),
        "secrets_redacted": secrets_redacted,
        "redacted_samples": redacted_samples,
        "quarantined_count": len(quarantined_ids),
        "quarantined_ids": quarantined_ids[:20],
        "flagged_code_count": len(flagged_code_ids),
    }
    return sanitized, report


def _audit_repo_dir(repo_dir: Path, max_docs: int | None = 2000) -> dict[str, Any]:
    """Audit a single indexed repo directory's docs.jsonl."""
    docs_path = repo_dir / "docs.jsonl"
    scanned = 0
    repo_unredacted = 0
    repo_quarantined = 0
    repo_inj = 0
    unredacted: list[dict[str, Any]] = []
    injection_hits: list[dict[str, Any]] = []

    if docs_path.is_file():
        with docs_path.open("r", encoding="utf-8") as f:
            for idx, line in enumerate(f):
                if max_docs is not None and idx >= max_docs:
                    break
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                scanned += 1
                if d.get("quarantined"):
                    repo_quarantined += 1
                text = d.get("text") or ""
                _, labels = redact_secrets(text)
                if labels:
                    repo_unredacted += 1
                    unredacted.append({"repo": repo_dir.name, "id": d.get("id"), "type": d.get("type"), "labels": labels})
                if d.get("type") in PROSE_TYPES and not d.get("quarantined") and detect_prompt_injection(text):
                    repo_inj += 1
                    injection_hits.append({"repo": repo_dir.name, "id": d.get("id"), "type": d.get("type")})

    summary = {
        "repo": repo_dir.name.replace("__", "/"),
        "slug": repo_dir.name,
        "docs_scanned": scanned,
        "unredacted": repo_unredacted,
        "quarantined": repo_quarantined,
        "injection_hits": repo_inj,
        "status": "CLEAN" if repo_unredacted == 0 else "NEEDS_REDACTION",
    }
    return {"summary": summary, "unredacted": unredacted, "injection_hits": injection_hits}


def sanitize_indexed_repo(index_dir: Path, slug: str) -> dict[str, Any]:
    """Sanitize an existing indexed repo's docs.jsonl in place atomically."""
    repo_dir = index_dir / slug
    docs_path = repo_dir / "docs.jsonl"
    if not docs_path.is_file():
        raise FileNotFoundError(slug)

    docs = []
    with docs_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                docs.append(json.loads(line))

    sanitized, report = sanitize_documents(docs)
    tmp = repo_dir / "docs.jsonl.tmp"
    with tmp.open("w", encoding="utf-8") as f:
        for d in sanitized:
            f.write(json.dumps(d, ensure_ascii=False) + "\n")
    tmp.replace(docs_path)

    stats_path = repo_dir / "stats.json"
    if stats_path.is_file():
        stats = json.loads(stats_path.read_text(encoding="utf-8"))
        stats["security"] = report
        stats_path.write_text(json.dumps(stats, indent=2), encoding="utf-8")
    return report


def audit_single_repo(index_dir: Path, slug: str, max_docs: int | None = None) -> dict[str, Any]:
    """Audit one specific indexed repository (all docs by default)."""
    res = _audit_repo_dir(index_dir / slug, max_docs=max_docs)
    return {**res["summary"], "unredacted_samples": res["unredacted"][:15]}


def audit_indexed_repos(index_dir: Path, max_docs_per_repo: int = 2000) -> dict[str, Any]:
    """Audit already-indexed docs.jsonl files for unredacted secrets or injection payloads."""
    if not index_dir.exists():
        return {"repos_audited": 0, "per_repo": [], "unredacted_secrets": [], "injection_hits": []}

    unredacted: list[dict[str, Any]] = []
    injection_hits: list[dict[str, Any]] = []
    per_repo: list[dict[str, Any]] = []
    repos_audited = 0

    for repo_dir in sorted(index_dir.iterdir()):
        if not (repo_dir / "docs.jsonl").is_file():
            continue
        repos_audited += 1
        res = _audit_repo_dir(repo_dir, max_docs=max_docs_per_repo)
        per_repo.append(res["summary"])
        unredacted.extend(res["unredacted"])
        injection_hits.extend(res["injection_hits"])

    return {
        "repos_audited": repos_audited,
        "per_repo": per_repo,
        "unredacted_secrets": unredacted[:25],
        "unredacted_count": len(unredacted),
        "injection_hits": injection_hits[:25],
        "injection_count": len(injection_hits),
    }

