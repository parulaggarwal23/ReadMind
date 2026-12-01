"""Collects every test result into one report for the DevOps Health tab.

Inputs (all optional, under backend/data/devops/):
    backend_tests.json            pytest --devops-report (current code)
    backend_tests.baseline.json   same tests run against the code BEFORE the fixes
    e2e_report.json               Playwright JSON reporter (current code)
    e2e_report.baseline.json      Playwright run BEFORE the fixes
    e2e-artifacts/                Playwright screenshots / traces of failures
backend/coverage.xml or data/devops/coverage.xml, data/ai-tests/report.md (Qodo Cover), devops/issues.yaml
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

from config import DEVOPS_REPORTS_DIR

BACKEND = Path(__file__).resolve().parent.parent
DEVOPS_DATA = DEVOPS_REPORTS_DIR
ISSUES_FILE = Path(__file__).resolve().parent / "issues.yaml"


def load_issues() -> list[dict]:
    return (yaml.safe_load(ISSUES_FILE.read_text(encoding="utf-8")) or {}).get("issues", [])


def _read(name: str):
    p = DEVOPS_DATA / name
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return None


# ------------------------------------------------------------------ Playwright JSON -> rows
def _walk_suites(suites, path=()):
    for s in suites or []:
        title = s.get("title", "")
        here = path + ((title,) if title and not title.endswith((".js", ".ts")) else ())
        for spec in s.get("specs", []):
            yield here, s.get("file", spec.get("file", "")), spec
        yield from _walk_suites(s.get("suites"), here)


def _rel_artifact(p: str) -> str | None:
    if not p:
        return None
    m = re.search(r"(e2e-artifacts(?:-baseline)?[\\/].+)$", p.replace("\\", "/"))
    return m.group(1) if m else None


def normalize_playwright(raw: dict | None, suite="e2e") -> dict | None:
    if not raw:
        return None
    rows = []
    for path, file, spec in _walk_suites(raw.get("suites")):
        for t in spec.get("tests", []):
            results = t.get("results", [])
            last = results[-1] if results else {}
            status = t.get("status")  # expected | unexpected | flaky | skipped
            outcome = {"expected": "passed", "unexpected": "failed", "flaky": "flaky",
                       "skipped": "skipped"}.get(status, last.get("status", "skipped"))
            annotations = t.get("annotations", []) + spec.get("annotations", [])
            issues = [a.get("description") for a in annotations if a.get("type") == "issue"]
            journey = next((a.get("description") for a in annotations if a.get("type") == "journey"), None)
            user_sees = next((a.get("description") for a in annotations if a.get("type") == "user"), "")
            err = (last.get("error") or {}).get("message", "") or \
                  "\n".join(e.get("message", "") for e in last.get("errors", []))
            shots = [_rel_artifact(a.get("path")) for a in last.get("attachments", [])
                     if a.get("contentType", "").startswith("image/")]
            rows.append({
                "id": " › ".join(path + (spec.get("title", ""),)),
                "name": spec.get("title", ""), "file": file, "outcome": outcome,
                "duration_s": round(sum(r.get("duration", 0) for r in results) / 1000, 2),
                "retries": max(0, len(results) - 1), "issues": [i for i in issues if i], "journey": journey,
                "kind": "e2e", "description": user_sees,
                "message": re.sub(r"\x1b\[[0-9;]*m", "", err)[:600],
                "screenshots": [s for s in shots if s],
                "project": t.get("projectName", ""),
            })
    stats = raw.get("stats", {})
    counts = {"passed": sum(r["outcome"] == "passed" for r in rows), "failed": sum(r["outcome"] == "failed" for r in rows),
              "skipped": sum(r["outcome"] == "skipped" for r in rows), "flaky": sum(r["outcome"] == "flaky" for r in rows)}
    return {"suite": suite, "runner": "playwright", "generated_at": stats.get("startTime", ""),
            "duration_s": round(stats.get("duration", 0) / 1000, 1), "counts": counts, "tests": rows,
            "git_sha": (raw.get("config", {}).get("metadata", {}) or {}).get("git_sha", "")}


# ------------------------------------------------------------------ coverage / AI tests
def coverage() -> dict | None:
    for p in (DEVOPS_DATA / "coverage.xml", BACKEND / "coverage.xml"):
        if p.exists():
            try:
                root = ET.parse(p).getroot()
            except ET.ParseError:
                return None
            files = []
            for c in root.iter("class"):
                files.append({"file": c.get("filename"), "pct": round(float(c.get("line-rate", 0)) * 100, 1)})
            files.sort(key=lambda f: f["pct"])
            return {"line_pct": round(float(root.get("line-rate", 0)) * 100, 1), "files": files}
    return None


def ai_tests() -> dict | None:
    p = BACKEND / "data" / "ai-tests" / "report.md"
    if not p.exists():
        return {"available": False,
                "message": "Qodo Cover has not generated tests yet. Add the GEMINI_API_KEY secret and run the "
                           "'AI test generation (Qodo Cover / CodiumAI)' workflow, then merge its PR."}
    rows = []
    for line in p.read_text(encoding="utf-8").splitlines():
        m = re.match(r"\|\s*`([^`]+)`\s*\|\s*`([^`]+)`\s*\|\s*([\d.n/a]+)%?\s*\|\s*([\d.n/a]+)%?\s*\|\s*(\d+)%", line)
        if m:
            rows.append({"source": m.group(1), "test_file": m.group(2), "before": m.group(3), "after": m.group(4),
                         "target": m.group(5)})
    return {"available": True, "rows": rows}


# ------------------------------------------------------------------ combine
def build() -> dict:
    backend = _read("backend_tests.json")
    backend_base = _read("backend_tests.baseline.json")
    e2e = normalize_playwright(_read("e2e_report.json"))
    e2e_base = normalize_playwright(_read("e2e_report.baseline.json"))

    base_outcome, base_shots, base_msg = {}, {}, {}
    for rep in (backend_base, e2e_base):
        for t in (rep or {}).get("tests", []):
            base_outcome[t["id"]] = t["outcome"]
            base_msg[t["id"]] = t.get("message", "")
            if t.get("screenshots"):
                base_shots[t["id"]] = t["screenshots"]

    tests = []
    for rep, suite in ((backend, "backend"), (e2e, "e2e")):
        for t in (rep or {}).get("tests", []):
            tests.append({**t, "suite": suite, "baseline": base_outcome.get(t["id"]),
                          "baseline_message": base_msg.get(t["id"], ""),
                          "baseline_screenshots": base_shots.get(t["id"], [])})

    issues = []
    for issue in load_issues():
        its = [t for t in tests if issue["id"] in t.get("issues", [])]
        failed = [t for t in its if t["outcome"] == "failed"]
        status = "untested" if not its else ("open" if failed else "fixed")
        before_failed = sum(1 for t in its if t.get("baseline") == "failed")
        issues.append({**issue, "status": status, "test_count": len(its), "failed_now": len(failed),
                       "failed_before": before_failed,
                       "baseline_available": any(t.get("baseline") for t in its)})

    def summary(rep):
        if not rep:
            return None
        return {k: rep.get(k) for k in ("suite", "runner", "generated_at", "git_sha", "duration_s", "counts", "python")}

    all_counts = {"passed": 0, "failed": 0, "skipped": 0, "flaky": 0}
    for t in tests:
        all_counts[t["outcome"]] = all_counts.get(t["outcome"], 0) + 1
    base_counts = {"passed": 0, "failed": 0}
    for t in tests:
        if t.get("baseline") in base_counts:
            base_counts[t["baseline"]] += 1

    return {
        "suites": {"backend": summary(backend), "e2e": summary(e2e),
                   "backend_baseline": summary(backend_base), "e2e_baseline": summary(e2e_base)},
        "counts": all_counts, "baseline_counts": base_counts,
        "issues": issues, "tests": tests, "coverage": coverage(), "ai_tests": ai_tests(),
    }


def markdown_summary(rep: dict) -> str:
    """Short Markdown summary for the GitHub Actions job summary."""
    c = rep["counts"]
    total = sum(c.values())
    lines = [f"### DevOps test report — {c.get('passed', 0)}/{total} passed"
             + (f", {c['failed']} failed" if c.get("failed") else ""), "",
             "| Issue | Severity | Status | Tests | Failing now | Failed before fix |", "|---|---|---|---|---|---|"]
    for i in rep["issues"]:
        icon = {"fixed": "✅", "open": "❌", "untested": "⚪"}[i["status"]]
        before = str(i["failed_before"]) if i["baseline_available"] else "–"
        lines.append(f"| {i['id']} {i['title']} | {i['severity']} | {icon} {i['status']} | {i['test_count']} | "
                     f"{i['failed_now']} | {before} |")
    failed = [t for t in rep["tests"] if t["outcome"] == "failed"]
    if failed:
        lines += ["", "**Failing tests**", ""]
        lines += [f"- `{t['id']}` — {t['message'][:160]}" for t in failed[:30]]
    return "\n".join(lines)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--summary", action="store_true", help="print a Markdown summary")
    ap.add_argument("--json", action="store_true", help="print the full combined report as JSON")
    a = ap.parse_args()
    report = build()
    print(json.dumps(report, indent=1) if a.json else markdown_summary(report))
