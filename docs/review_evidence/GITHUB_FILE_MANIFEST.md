# LifePilot GitHub File Manifest

Initial-commit review. The repository has now been initialized and the approved source, tests, documentation, and safe configuration examples are staged for review. No commit, remote, or upload has been created. Categories describe publication guidance; `Manual review` means inspect the file before publication. Files staged from that category received a staged-content review for this initial proposal.

## Directory-level classification

| Path | Classification | Guidance |
|---|---|---|
| `app.py` | Include | Streamlit entry point; secret scan and staged diff review still required. |
| `lifepilot/` | Include | Application source, providers, persistence, routing, weather, notifications and ML helpers. Review for literals and diagnostics before staging. |
| `tests/` | Include | Mocked unit tests; ensure fixtures remain synthetic/test-only and contain no real addresses, phone numbers, or credentials. |
| `docs/` | Manual review | Publish useful setup, architecture, methodology and feature documentation. Check review screenshots and reports for local paths or personal data. |
| `docs/review_evidence/` | Manual review | The current status/audit/manifest files contain project-local context; review before making public. Add only redacted screenshots. |
| `scripts/` | Manual review | Review `diagnose_tomtom_destination.py` for request data/log safety and `register_lifepilot_toast_shortcut.ps1` for local paths and user-specific settings. |
| `data/raw/` | Exclude | Holds the original Technion trajectory Excel workbooks; redistribution rights are unclear. |
| `models/ml_traffic/chennai_vehicle_speed_pipeline.joblib` | Exclude | Derived from the Technion dataset; redistribution rights are not clarified. |
| `models/ml_traffic/metadata.json` | Manual review | Needed with the artifact for the dashboard, but inspect source filenames, local paths and metadata before publication. |
| `.lifepilot/` | Exclude | Local user goal and monitoring SQLite databases. Contains or may contain private goals, addresses, coordinates, preferences and history. |
| `.venv/`, `__pycache__/`, `.pytest_cache/`, `.pytest-tmp*/` | Exclude | Environment, compiled files, test caches and temporary workspaces. |
| `.env` and any real `.env.*` | Exclude | Local secrets. Only `.env.example` is allowed. |
| `.streamlit/secrets.toml` | Exclude | Streamlit secrets store. |
| `.gitignore` | Include | Updated ignore rules are intended for the repository. |
| `.env.example` | Include | Template only; verify placeholders before staging (see check result below). |
| `requirements.txt` | Include | Required dependency manifest. |
| `README.md` | Manual review | Check paths, claims, screenshots, setup steps, and any copied credentials/personal data. |
| `*.sqlite*`, `*.db*`, `*.log`, `*.bak`, `*.backup`, `*.tmp` | Exclude | Runtime state, logs, backups and transient files. |
| `.idea/`, `.vscode/`, `.vs/`, OS metadata | Exclude | IDE-specific and machine-specific workspace files. |

## Important files

| File | Classification | Reason |
|---|---|---|
| `app.py` | Include | UI and orchestration. |
| `lifepilot/config.py` | Include | Reads environment configuration; does not require committed secrets. |
| `lifepilot/goal_store.py`, `lifepilot/routing/job_store.py` | Include | SQLite persistence implementation; local DB files themselves are excluded. |
| `lifepilot/ml_traffic/dashboard.py`, `prediction.py`, `training.py`, `features.py`, `data.py` | Include | ML implementation source, subject to normal review. |
| `models/ml_traffic/metadata.json` | Manual review | Contains model/dataset metadata; review for local paths and redistribution details. |
| `models/ml_traffic/chennai_vehicle_speed_pipeline.joblib` | Exclude | Derived trained artifact; hold until dataset terms clarify redistribution. |
| `data/raw/technion/*.xlsx` | Exclude | Original data files; download page does not specify a clear redistribution license. |
| `tests/test_ml_traffic.py` and other `tests/test_*.py` | Include | Test code; no live provider calls should be introduced. |
| `scripts/diagnose_tomtom_destination.py` | Manual review | Ensure no full request URL, key, precise coordinates, or real address is logged. |
| `scripts/register_lifepilot_toast_shortcut.ps1` | Manual review | May contain machine-specific shortcut/working-directory defaults; avoid publishing personal paths. |
| `docs/ml_dataset_validation.md`, `docs/ml_traffic_model.md`, `docs/methodology.md` | Manual review | Keep attribution and limitations; confirm no raw/private data or unsupported license claims. |
| `docs/review_evidence/FINAL_REVIEW_STATUS.md`, `GITHUB_PUBLICATION_AUDIT.md` | Manual review | Review local project paths and audit-only environment details before public release. |

## Checks and remaining publication blockers

- `.gitignore` now excludes real environment files, SQLite/runtime state, Python environments/caches, pytest temporary directories, logs/backups/temp files, Streamlit secrets, IDE files, `data/raw/`, and the ML joblib/pickle artifact.
- `.env.example` was checked for populated credential values without printing values; it contains placeholders only. Keep the `.env.example` exception to the `.env.*` ignore rule.
- The application handles a missing or invalid ML artifact: `load_dashboard_summary()` catches loading/validation failures and returns an unavailable status with a stable, non-sensitive message. `app.py` displays that message. A mocked regression test covers missing model behavior in `tests/test_ml_traffic.py`.
- Excluding the model means the public clone’s ML panel will show the existing unavailable message until an approved artifact is obtained or created locally. Do not alter that behavior just to make the initial commit appear complete.
- The source dataset page provides downloads but no clear dataset redistribution license. Keep both Excel workbooks private until the provider or supervisor confirms permission. Treat the trained model as a possible derivative and likewise withhold it pending clarification.
- This is not a substitute for `git status --ignored`, `git check-ignore -v`, a staged-content secret scan, or a final human review after Git is deliberately initialized.
