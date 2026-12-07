# GitHub Publication Security Audit

Audit date: 7 December 2026. Scope: local `D:\Vit_project\LifePilot` workspace. No Git repository was initialized, no files were uploaded, and no application functionality or user data was changed. Secret scanning reported filenames/categories only; secret values were not printed.

## Recommendation

**Not yet safe to publish.** The checked-in candidate tree currently contains `.env` (ignored), local SQLite databases, two raw Excel datasets whose original download page does not state a redistribution license, and numerous `.pytest-tmp*` directories not covered by the current ignore rules. Confirm ignore behavior and stage only reviewed files before the first commit. Do not publish the local working directory wholesale.

## Safe-to-publish candidates

After manual review and a fresh secret scan, likely publish:

- `app.py`, `lifepilot/**/*.py`, and `tests/**/*.py` (source and mocked tests).
- `requirements.txt`, `.gitignore`, and `.env.example` after confirming placeholders remain blank/non-secret.
- `README.md` and selected architecture, setup, methodology, and feature documentation under `docs/`.
- `models/ml_traffic/metadata.json` only after reviewing source-file names/metadata and removing machine-local paths or personal details if present.
- `docs/review_evidence/FINAL_REVIEW_STATUS.md` and this audit after reviewing for local-only details.

The project has no Git metadata at its root, so these are candidate classifications, not a reviewed Git diff or staging list.

## Exclude from publication

- `.env` — present locally; it is correctly listed in `.gitignore`. Treat it as containing credentials and keep it private.
- `.lifepilot/` — contains `goals.sqlite3` and `monitoring.sqlite3` (about 90 KB and 111 KB). These are runtime stores and may contain goals, task progress, route addresses/coordinates, notification preferences, provider status, and message history. Never publish them.
- `.venv/`, `__pycache__/`, `*.pyc`, `.pytest_cache/`, and all `.pytest-tmp*` directories. The current `.gitignore` already covers several Python caches and `.venv`, but does not cover the many `.pytest-tmp*` directories found in this workspace.
- `data/raw/technion/ChennaiTrajectoryData2.45-3.00PM.xlsx` and `ChennaiTrajectoryData3.00-3.15PM.xlsx` (about 14.0 MB total): exclude unless redistribution permission/license is established.
- `models/ml_traffic/chennai_vehicle_speed_pipeline.joblib` (about 4.3 KB): exclude pending dataset redistribution review; see below. It is needed by the current ML dashboard at runtime, so omitting it means the published app must show its existing “model unavailable” state until the artifact is separately provided or permission is resolved.
- Logs, database backups, exports, local screenshots containing private addresses/phone numbers, and any future `.bak`, `.log`, `*.sqlite*`, `*.db`, or archive files.

## Secret and personal-information findings

- `.env` exists locally and must not be staged. Its values were not read into command output or this report.
- `config.py` loads the project-root `.env`; source uses environment-backed settings. `.env.example` should contain names and blank placeholders only. Recheck it before staging, especially TomTom and WhatsApp fields.
- A narrow scan for common provider/API token formats and private-key headers in source, docs, tests, and `.env.example` did not print any matching file paths. This is not a complete secret scanner and does not prove absence of secrets.
- SQLite stores are ignored but contain private user/runtime data by design. Do not inspect them by dumping records; do not publish them.
- Review `scripts/diagnose_tomtom_destination.py`, documentation, sample screenshots, test fixtures, and metadata for copied addresses, phone numbers, coordinates, or request URLs before publication. Diagnostics should never contain full API URLs with query keys.
- The audit did not print phone numbers or credential values.

## `.env.example` and ignore rules

`.gitignore` currently excludes `.env`, `.venv/`, Python bytecode/cache folders, Streamlit secrets, and `.lifepilot/`. Preserve those rules. Add rules before staging for at least:

```gitignore
.pytest-tmp*/
data/raw/
*.sqlite
*.sqlite3
*.db
*.log
*.bak
*.backup
```

Do not broadly ignore all of `models/` if the dashboard is expected to work from a clone; instead make an explicit decision about the ML artifact and document how to obtain it. `requirements.txt` should remain publishable. A follow-up audit should verify `.env.example` placeholders and run `git check-ignore` after Git is intentionally initialized; neither was performed as part of this no-Git audit.

## ML artifact dependency

The Streamlit Route Monitoring page calls `lifepilot.ml_traffic.dashboard.load_dashboard_summary`, which lazily loads `models/ml_traffic/chennai_vehicle_speed_pipeline.joblib` and `metadata.json`. The joblib artifact is therefore required for the experiment panel to show saved metrics as available. The panel handles missing/bad artifacts with a clear unavailable message. The artifact contains a fitted model derived from the Technion trajectories and should be treated as a derivative of the source data for redistribution review.

## Dataset licensing and redistribution

The Technion download page describes the Chennai trajectory files as publicly shared/downloadable and cites Kanagaraj et al. (2015), but the page does not state a clear dataset license or explicit redistribution permission. Public download is not itself permission to republish the original workbooks. The paper’s availability statement likewise does not establish a license for mirroring the files. Therefore exclude the workbooks from a public repository until the rights holder’s terms are confirmed. Include source citation and instructions for obtaining data from the official page instead.

Because the trained pipeline is derived from those observations, do not assume the model artifact is automatically redistributable. Ask the dataset provider or institutional supervisor whether trained artifacts/derived model parameters may be published; otherwise exclude the artifact and document local retraining/placement steps. Keep the app’s existing missing-artifact handling.

Sources checked:

- [Technion Mixed Traffic Trajectory Data page](https://toledo.net.technion.ac.il/mixed-traffic-trajectory-data/)
- [Kanagaraj et al. (2015), Trajectory data and flow characteristics of mixed traffic](https://doi.org/10.3141/2491-01)
- [Technion dataset description PDF](https://toledo.net.technion.ac.il/files/2014/10/TrajectoryDataDescription.pdf)

## Manual review checklist before publication

1. Add the recommended ignore rules, then initialize Git only when ready and verify ignored paths with `git check-ignore -v`.
2. Inspect `git status --short --ignored`; stage only source/docs/tests and approved artifacts.
3. Use a dedicated secret scanner over all staged content. Never print matched values in logs or review output.
4. Confirm `.env.example` is placeholders only and `.env` is ignored.
5. Keep SQLite stores, `.env`, raw workbooks, caches, logs, backups, and unredacted screenshots out of the index.
6. Obtain written clarification on redistribution of the workbooks and trained model before publishing either.
7. Inspect the staged diff for personal addresses, exact coordinates, phone numbers, local user paths, and accidental credentials.
