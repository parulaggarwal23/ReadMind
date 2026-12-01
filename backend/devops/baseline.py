"""Record the "before the fixes" results that the DevOps Health tab shows next to today's results.

Run the CURRENT tests against an OLDER checkout of ReadMind, then normalise the results:

    # 1. backend: copy tests/conftest.py, tests/test_devops_*.py (not test_devops_tooling.py),
    #    devops/pytest_report.py and devops/dependency_doctor.py (the measuring tools) into the old checkout
    pytest --devops-report=<this repo>/backend/data/devops/backend_tests.baseline.json
    # 2. browser: run frontend/e2e against the old UI + API with E2E_EXTERNAL=1 and
    #    E2E_JSON=<this repo>/backend/data/devops/e2e_report.baseline.json, then:
    python -m devops.baseline --e2e-artifacts <old checkout>/backend/data/devops/e2e-artifacts

Tests that could not run on the old code because the measuring tool itself was missing (the Fault Lab
switch or the DevOps tab) are recorded as "skipped" with that reason — not as failures of the old code.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path

from config import DEVOPS_REPORTS_DIR as DEVOPS  # noqa: E402
NOT_RUNNABLE = [
    (r"fault endpoint for (\w+)", "Not runnable on the old code: the Fault Lab (used to inject '{0}') did not exist. "
                                  "The backend tests for this issue show the old behaviour."),
    (r"^$", "Not runnable on the old code: the DevOps Health tab did not exist."),
]
DEVOPS_TAB_TESTS = ("Fault Lab switch", "catalogued issue")


def normalise(raw: dict, artifacts: Path | None) -> dict:
    out_dir = DEVOPS / "e2e-artifacts-baseline"

    def walk(suites):
        for s in suites or []:
            yield from walk(s.get("suites"))
            for spec in s.get("specs", []):
                yield spec

    for spec in walk(raw.get("suites")):
        for t in spec.get("tests", []):
            for r in t.get("results", []):
                err = re.sub(r"\x1b\[[0-9;]*m", "", (r.get("error") or {}).get("message", ""))
                for pat, why in NOT_RUNNABLE:
                    m = re.search(pat, err) if pat != r"^$" else None
                    tab_test = pat == r"^$" and any(k in spec["title"] for k in DEVOPS_TAB_TESTS)
                    if m or tab_test:
                        t["status"] = "skipped"
                        r["status"] = "skipped"
                        r["error"] = {"message": why.format(*(m.groups() if m else ("",)))}
                        r["attachments"] = []
                        break
                for a in r.get("attachments", []):
                    p = a.get("path") or ""
                    mm = re.search(r"e2e-artifacts[\\/](.+)$", p)
                    if not mm or not a.get("contentType", "").startswith("image/"):
                        continue
                    rel = mm.group(1)
                    if artifacts and (artifacts / rel).exists():
                        (out_dir / rel).parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(artifacts / rel, out_dir / rel)
                    a["path"] = f"e2e-artifacts-baseline/{rel}"
                r["attachments"] = [a for a in r.get("attachments", []) if a.get("contentType", "").startswith("image/")]
    return raw


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--e2e-artifacts", type=Path, default=None, help="old checkout's e2e-artifacts folder")
    ap.add_argument("--label", default="before-fixes", help="how the old code is named in the report")
    args = ap.parse_args(argv)
    path = DEVOPS / "e2e_report.baseline.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(normalise(raw, args.e2e_artifacts), indent=1), encoding="utf-8")
    raw.setdefault("config", {}).setdefault("metadata", {})["git_sha"] = args.label
    path.write_text(json.dumps(raw, indent=1), encoding="utf-8")
    bt = DEVOPS / "backend_tests.baseline.json"
    if bt.exists():
        b = json.loads(bt.read_text(encoding="utf-8"))
        b["git_sha"] = args.label
        bt.write_text(json.dumps(b, indent=1), encoding="utf-8")
    print(f"normalised {path} (label: {args.label})")


if __name__ == "__main__":
    main()
