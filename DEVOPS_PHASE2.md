# DevOps Phase 2 — DevOps problems seen from the developer's and user's side

**Goal (from the brief):** focus on DevOps challenges from a developer's perspective (CI/CD pipeline failures,
dependency issues, testing errors) and bring the test results into the UI, so developers can see the test
cases for what a user can run into on the site, and how each one was fixed.

**What we did**

1. Audited ReadMind and found **17 real issues** that a user or developer hits, each reproduced in this codebase.
2. Wrote **120 automated test cases**:
   - 78 backend API tests
   - 13 infrastructure tests (k8s / Docker / nginx files)
   - 19 Playwright user journeys in a real browser
   - 10 tests of the tooling itself
3. Fixed every issue.
4. Ran the **same tests against the code before the fixes** (the uploaded zip). **53 of the tests that could run
   on the old code failed**; after the fixes **120/120 pass**.
5. Added a **🧪 DevOps Health** tab that shows all of this inside the app:
   - every test case, grouped by issue
   - before → after results, with a screenshot of what the user saw before the fix
   - the CI/CD pipeline with automatic failure diagnosis
   - dependency health
   - a Fault Lab for reproducing failures live

## The 17 issues

| ID | What the user / developer experiences | Category | Sev. | Tests | Failed before |
|---|---|---|---|---|---|
| DEV-01 | `DELETE /api/repos/%2E%2E` deletes **every** repository's data | Security | critical | 6 | 3 |
| DEV-02 | Adding a repo ends in **504 Gateway Timeout**: ingestion takes ~23 min, nginx waits 300 s, and a retry starts a duplicate | Deployment | high | 6 | 6 |
| DEV-03 | "Verify repo" says **valid** when GitHub answered 403 / 401 / 5xx, so ingestion fails 20 min later | Reliability | high | 6 | 5 |
| DEV-04 | GitHub webhook accepts **forged** push events | Security | high | 3 | 2 |
| DEV-05 | The **model dropdown does nothing**: it was hard-coded and never sent to the backend | Config drift | medium | 4 | 4 |
| DEV-06 | LLM quota used up → **12 provider calls for one question** (36 during an outage), then a raw `ClientError: 429` | Reliability | high | 7 | 4 |
| DEV-07 | Update polling makes **1 GitHub call per tab every 12 s** (20 polls = 20 calls), which exhausts the quota | Reliability | medium | 4 | 4 |
| DEV-08 | `/api/health` always says "ok", so pods with a placeholder API key still get traffic | Deployment | high | 8 | 7 |
| DEV-09 | `kubectl apply -k k8s/` → pods **Pending** (PVC never defined); replicas serve stale indexes; Chroma errors give a 500 | Deployment | critical | 5 | 4 |
| DEV-10 | New pods download models into an emptyDir and the liveness probe kills them (**CrashLoop during autoscaling**) | Deployment | high | 2 | 2 |
| DEV-11 | **Version skew** after a deploy (`:latest` + IfNotPresent, cacheable index.html, no version endpoint) | Release | medium | 5 | 5 |
| DEV-12 | **Green CI, broken image**: the two requirements files drift (`numpy` was missing from CI) | CI & deps | medium | 3 | 1 |
| DEV-13 | One rendering error **blanks the whole app** | Frontend | medium | 1 | 1 |
| DEV-14 | Fresh deployment is a **dead end**: the "Add repository" form is never shown | Deployment | high | 1 | 1 |
| DEV-15 | Gateway errors show **"Unexpected token '<'"** in alert() pop-ups | Frontend | medium | 2 | 2 |
| DEV-16 | Production config allows **any origin** (CORS `*`) | Security | low | 1 | 1 |
| DEV-17 | Two users syncing the same push **double-count** it (commit count 4 instead of 3); the write is not atomic | Reliability | medium | 1 | 1 |

Root cause, fix and the files changed for every issue are listed in `backend/devops/issues.yaml`; the
DevOps Health tab shows the same information.

## How test results get into the UI

```
pytest  ──(devops/pytest_report.py plugin, @pytest.mark.issue("DEV-xx"))──► data/devops/backend_tests.json
Playwright ──(annotation {type:"issue"}, JSON reporter, screenshots)──────► data/devops/e2e_report.json + e2e-artifacts/
same tests on the old code ───────────────────────────────────────────────► *.baseline.json + e2e-artifacts-baseline/
pytest --cov ─────────────────────────────────────────────────────────────► data/devops/coverage.xml
dependency_doctor / pip-audit / npm audit ────────────────────────────────► data/devops/dependencies.json …
GitHub Actions API (or the local pipeline) ──► devops/ci_analyzer.py (classifies failures) ──► pipeline view
                                  devops/test_report.py merges everything ──► GET /api/devops/* ──► 🧪 DevOps Health tab
```

In CI, `.github/workflows/ci.yml` produces all of these. The `devops-report` job uploads them as the
**devops-reports** artifact and writes a Markdown summary to the run page. Locally, **▶ Run checks now** in the tab (or
`make devops-check`) runs the pipeline steps and refreshes the tab.

## The DevOps Health tab

| View | Shows |
|---|---|
| Overview | Issues fixed, tests passing (and how many failed before), pipeline success rate, dependency findings, coverage, live readiness checks |
| User journeys & tests | One card per issue: what the user does, what went wrong, root cause, fix, files. Under it, every test case (backend / infrastructure / browser) with its **before → now** result. Click a row to see the failure message and the screenshot of the old app |
| CI/CD pipeline | GitHub Actions runs (live with `GITHUB_TOKEN`) or local runs. Each failure gets a category (dependency resolution, Python version, missing module, test failure, build, Docker, timeout, rate limit, missing secret), the evidence line, the fix, and flags flaky runs |
| Dependencies | Drift between requirements files, Python-version consistency, unpinned packages, tools that only run on some Python versions, pip-audit and npm audit vulnerabilities |
| Fault Lab | Switches that make Gemini (quota, outage, bad key, slow), ChromaDB or GitHub (rate limit, down) fail on purpose. Each switch says what the user saw before and sees now. Turn one on, then use the Ask tab |

## Pipeline & dependency work

- **`ci.yml`** is split into jobs:
  - `backend-tests`: with coverage and the JSON report
  - `dependency-health`: dependency doctor `--strict`, pip-audit, npm audit
  - `frontend-build`
  - `e2e`: Playwright against a real backend with a mock LLM
  - `devops-report`: merges everything
  - `docker-build`: images tagged with the commit SHA
  - Python 3.11 is used everywhere, the same as the Dockerfile.
- **Dependabot** (`.github/dependabot.yml`) proposes weekly grouped updates for pip, npm, Actions and Docker.
- **`requirements-e2e.txt`** installs the e2e backend without torch.
- The CI failure classifier recognises the problems this project actually hit. One example: Qodo Cover failing on
  Python 3.13 because `tree_sitter_languages` has no wheel for it.

## How the "before" results were produced

The same test files were copied into the uploaded zip and run there. The pytest JSON reporter and the
dependency doctor were copied too; they are measuring tools, not fixes.

- **Backend:** 43 of 84 failed; the failure messages are kept, e.g. "12 provider calls for one question".
- **Browser:** 10 failed and 2 passed. 7 could not run on the old code because they need the Fault Lab or the
  DevOps tab, which did not exist then; they are marked *not runnable*, not *failed*. For those issues, the
  backend tests show the old behaviour.

Re-create the baseline with `python -m devops.baseline` (instructions in the file).

## Run it

```bash
cd backend && pip install -r requirements.txt
LLM_PROVIDER=mock EMBED_MODEL=hash pytest -q --devops-report=data/devops/backend_tests.json   # 101 backend tests
cd ../frontend && npm install && npx playwright install chromium
npm run test:e2e                                                                               # 19 user journeys
make devops-check                                                                              # local pipeline → tab
```

New settings (`.env` / configmap):
- `GITHUB_WEBHOOK_SECRET`
- `LLM_MODEL_OPTIONS`
- `LLM_DEADLINE_S`, `LLM_MAX_ATTEMPTS`, `LLM_FALLBACK_MODELS`
- `UPDATE_CHECK_TTL`
- `WARMUP`, `WARMUP_INDEXES`
- `DEVOPS_FAULTS_ENABLED`, `DEVOPS_ALLOW_RUNS` (both `false` in production)
- `DEVOPS_REPORTS_DIR`
- `CI_GITHUB_REPO`
