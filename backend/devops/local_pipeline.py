"""Run the CI pipeline's steps on this machine and record them like a CI run.

    python -m devops.local_pipeline              # backend steps
    python -m devops.local_pipeline --frontend   # + npm run build

Writes data/devops/local_pipeline.json (last 20 runs). Failures are classified by ci_analyzer.classify,
so the DevOps tab can show the same "why it failed / how to fix" view as for GitHub Actions runs.
Also refreshes data/devops/backend_tests.json and dependencies.json.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from devops.ci_analyzer import classify

BACKEND = Path(__file__).resolve().parent.parent
ROOT = BACKEND.parent
from config import DEVOPS_REPORTS_DIR  # noqa: E402

OUT = DEVOPS_REPORTS_DIR


def _git_sha() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short=7", "HEAD"], cwd=ROOT, capture_output=True,
                              text=True, timeout=5).stdout.strip() or "local"
    except Exception:  # noqa: BLE001
        return "local"


def steps(frontend: bool) -> list[dict]:
    py = sys.executable
    env = {"LLM_PROVIDER": "mock", "EMBED_MODEL": "hash", "WARMUP": "false"}
    s = [
        {"name": "Dependency consistency (pip check)", "cmd": [py, "-m", "pip", "check"], "cwd": BACKEND},
        {"name": "Compile backend", "cmd": [py, "-m", "compileall", "-q", "."], "cwd": BACKEND},
        {"name": "Backend + infra tests", "cwd": BACKEND, "env": env,
         "cmd": [py, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--junitxml", str(OUT / "backend_junit.xml"),
                 f"--devops-report={OUT / 'backend_tests.json'}"]},
        {"name": "Dependency doctor", "cmd": [py, "-m", "devops.dependency_doctor"], "cwd": BACKEND},
    ]
    if frontend and shutil.which("npm"):
        s.append({"name": "Frontend build", "cmd": ["npm", "run", "build"], "cwd": ROOT / "frontend"})
    return s


def run(frontend: bool = False) -> dict:
    OUT.mkdir(parents=True, exist_ok=True)
    started = time.time()
    results, failures = [], []
    for st in steps(frontend):
        t = time.time()
        try:
            p = subprocess.run(st["cmd"], cwd=st["cwd"], capture_output=True, text=True, timeout=900,
                               env={**os.environ, **st.get("env", {})})
            rc, log = p.returncode, (p.stdout + "\n" + p.stderr).strip()
        except subprocess.TimeoutExpired:
            rc, log = 124, "Timeout: step exceeded 900 s"
        except FileNotFoundError as e:
            rc, log = 127, f"{e}"
        tail = "\n".join(log.splitlines()[-120:])
        res = {"name": st["name"], "command": " ".join(map(str, st["cmd"])), "conclusion": "success" if rc == 0 else "failure",
               "exit_code": rc, "duration_s": round(time.time() - t, 1), "log_tail": tail[-4000:]}
        results.append(res)
        if rc != 0:
            failures.append({"job": "local", "step": st["name"], "url": "", "classification": classify(tail),
                             "log_tail": tail[-4000:]})
    run_rec = {"id": int(started), "workflow": "CI (local run)", "status": "completed",
               "conclusion": "failure" if failures else "success", "branch": "local", "sha": _git_sha(),
               "event": "manual", "title": "Local pipeline", "url": "", "flaky": False,
               "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
               "duration_s": round(time.time() - started), "steps": results, "failures": failures}
    path = OUT / "local_pipeline.json"
    history = json.loads(path.read_text(encoding="utf-8")).get("runs", []) if path.exists() else []
    data = {"source": "local", "repo": "local checkout", "fetched_at": run_rec["created_at"],
            "runs": [run_rec] + history[:19]}
    path.write_text(json.dumps(data, indent=1), encoding="utf-8")
    return run_rec


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--frontend", action="store_true")
    args = ap.parse_args(argv)
    rec = run(args.frontend)
    for s in rec["steps"]:
        print(f"{'✔' if s['conclusion'] == 'success' else '✘'} {s['name']} ({s['duration_s']} s)")
    for f in rec["failures"]:
        print(f"  → {f['step']}: {f['classification']['title']} — {f['classification']['fix']}")
    return 0 if rec["conclusion"] == "success" else 1


if __name__ == "__main__":
    sys.exit(main())
