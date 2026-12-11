# LifePilot final application-readiness status

Audit date: 11 December 2026 (Asia/Kolkata)

## Scope and safety

The application source, configuration, documentation, tests, Git state, and local SQLite schemas were inspected. Both project databases were opened read-only and passed SQLite integrity checks. No monitoring jobs, preferences, credentials, or production database records were changed. No TomTom, Open-Meteo, Meta, or Ollama live request was made. No WhatsApp message was sent. No browser verification had been performed at the initial audit; the later screenshot review is recorded below.

The full pytest suite was run with provider credential environment variables blanked and pytest's cache provider disabled. The suite includes an ML unit test that fits disposable estimators in a temporary directory; the saved project model was not retrained or replaced. Python syntax was checked by compiling source text in memory to avoid writing bytecode.

## Architecture summary

- `app.py` is the Streamlit entry point and routes between Overview, Plan with AI, My Plans, and Route Monitoring.
- `lifepilot/` contains planning, persistence, scheduling, routing, monitoring, weather, notifications, WhatsApp, and ML modules.
- Personal goals and monitoring jobs are persisted separately in SQLite under `.lifepilot/`.
- The in-app monitoring scheduler processes opted-in due jobs while Streamlit is running.
- The Chennai ML pipeline predicts individual vehicle speed for a historical Saidapet sample. It is not converted into a TomTom route-duration estimate.
- Appointment dates and times are parsed from user-entered text and form fields. Google Calendar synchronization is not implemented.

## Validation

| Check | Verified result |
|---|---|
| Full pytest suite | 411 passed (latest reported full-suite result; duration not recorded here) |
| Goal-store and monitoring migration tests | 50 passed |
| Python syntax | 73 Python sources compiled in memory |
| Dependency consistency | `pip check`: no broken requirements |
| Diff whitespace | `git diff --check`: no whitespace errors; Git emitted line-ending normalization warnings |
| ML dependencies recorded by saved metadata | scikit-learn 1.9.1, joblib 1.6.0, pandas 3.0.6, NumPy 2.5.4 |
| Workbook reader | openpyxl 3.1.5 installed and now declared in requirements |

No live API or message delivery was verified by these checks.

## Screenshot evidence review (11 December 2026)

The user-provided screenshots were inspected as images. The original captures remain
unchanged; numbered copies are in `docs/review_evidence/screenshots/`.

| Screenshot | Verified visually | Not established by the screenshot |
|---|---|---|
| `01_overview.png` | Overview landing page, light theme, wide desktop canvas, and sidebar links to all four sections. | Overview metrics or navigation behavior. |
| `02_plan_with_ai.png` | Demo interview plan, task editor, priorities, and time-budget summary are rendered. | Plan generation/edit/save behavior or persistence. The top of the form is outside the capture. |
| `03_my_plans.png` | Historical My Plans capture with a saved plan, task controls, and the duration editor. | Excluded from final evidence because it shows the pre-fix `StreamlitValueAssignmentNotAllowedError` at Save task durations. |
| `04_route_monitoring.png` | The image is labelled Route Monitoring but displays Overview metrics and the ML panel. | Excluded as Route Monitoring evidence; it does not show the Route Monitoring page. |
| `06_ml_dashboard.png` | The local pipeline is shown as available, live prediction as unavailable, and saved held-out metrics, dataset scope, comparison, and separate evidence categories are displayed. | Model inference from live vehicle observations or traffic API integration. |

No valid Route Monitoring screenshot, `05_route_map.png`, WhatsApp settings screenshot,
or smaller-screen capture is available. The screenshots show a light, wide desktop
layout; primary headings and metric values are readable, while secondary labels appear
very pale. A Streamlit help prompt overlays the upper-right in several images. No
screenshot was edited or fabricated. Five unnumbered files are duplicates of numbered
captures (`overview.png`, `planwithai.png`, `myplan.png`, `route monitoring.png`, and
`ml.png`) and are not part of the preferred evidence set. Original files remain intact.
Because excluded images remain in this directory, do not stage the folder recursively;
select only the individual evidence files that are approved for publication.

**Functional verification remains separate:** images do not establish button behavior,
database writes, route/weather API success, WhatsApp consent/delivery, or completed
workflows. No external API or message was triggered in this phase. The My Plans error
shown in the old capture is addressed in code as described below; there is no
post-fix browser capture verifying the duration-save workflow.

The captured exception came from Streamlit's read-only `FormSubmitter:` key being
included in saved workspace widget state and restored after the corresponding widget
had been created. `lifepilot/ui_navigation.py` now excludes these transient submitter
keys from stashing and restoration, while editable duration keys remain preserved.
Regression tests cover filtering/restoration of submitter state and duration-state
round-tripping. The latest reported full suite is 411 passed; no post-fix browser
interaction has been captured.

Latest reported full pytest result: 411 passed. This phase did not rerun the test suite.
Earlier Python compilation and whitespace-check results remain historical checks and
do not establish post-fix browser behavior.

The demonstration sequence and evidence descriptions are in [`DEMO_GUIDE.md`](DEMO_GUIDE.md).

## Application sections

| Section | Implementation evidence | Limitations |
|---|---|---|
| Overview | Screenshot `01_overview.png` shows the landing workspace and sidebar. | Metrics are not in this capture; screenshot does not test navigation. |
| Plan with AI | Screenshot `02_plan_with_ai.png` shows a rendered Demo interview plan and task editor. | Save/persistence workflow not established by image. |
| My Plans | `lifepilot/ui_navigation.py` excludes transient Streamlit form-submit keys from workspace-state persistence; regression tests passed in the latest reported suite. | The old screenshot shows the pre-fix exception. Post-fix duration saving has not been browser-verified. |
| Route Monitoring | Route page implementation and mocked tests exist. | The image labelled `04_route_monitoring.png` is Overview content; no valid Route Monitoring screenshot or live TomTom request is available. |
| Weather and future appointments | Open-Meteo parsing and appointment assessment have mocked tests. | No live forecast or future-trip refresh was requested. |
| Route map | Route geometry and map-selection code/tests exist. | No route-map screenshot supplied; visual map rendering and alternatives remain unverified. |
| WhatsApp settings and route sharing | Template payload, consent, confirmation, deduplication, and failure cases have mocked tests. | No Meta API call or message send was made; token validity and template approval were not checked. |
| Chennai ML dashboard | Screenshot `06_ml_dashboard.png` shows model availability, held-out metrics, scope, and live-prediction-unavailable state. | No compatible live vehicle input feed is connected; screenshot is not a functional inference test. |

## Saved ML experiment

The saved metadata reports 112,659 source observations and 83,336 retained examples. The held-out chronological test metrics are:

| Model | MAE (km/h) | RMSE (km/h) | R2 |
|---|---:|---:|---:|
| Linear Regression | 2.499863 | 3.423807 | 0.436690 |
| Persistence baseline | 3.422546 | 4.636308 | -0.032936 |
| Random Forest | 2.502527 | 3.427594 | 0.435443 |

The model predicts next-observation speed for an individual vehicle. It is based on about 30 minutes of historical trajectories from one Saidapet road section on 13 February 2014. It is not a city-wide, route-duration, congestion, or day-ahead predictor. Compatible live vehicle observations are not connected, so live prediction remains unavailable.

The dataset page and guide do not state an explicit redistribution license. Keep the raw workbooks and derived joblib artifact out of Git until reuse terms are clarified.

## Metadata and utility-script publication review

`models/ml_traffic/metadata.json` contains the dataset citation and source workbook
names, geographic/date scope, aggregate counts, feature and target descriptions,
evaluation results, and processing caveats. It contains no absolute local paths or
credentials in the inspected content and does not contain row-level observations. It
is suitable for academic review as descriptive experiment metadata only after the
dataset reuse terms are clarified; keep it out of a public release until that review
is complete. The raw workbooks and derived model artifact remain excluded.

`scripts/diagnose_tomtom_destination.py` contains no embedded credential, but running
it makes a live TomTom destination lookup and prints candidate address labels locally.
Keep it out of the initial public set unless the live-request behavior and output
privacy are deliberately documented and reviewed.

`scripts/register_lifepilot_toast_shortcut.ps1` contains no API credential, but embeds
an absolute local installation path and can replace a per-user Start Menu shortcut
after confirmation. Keep it out of the initial public set until the path is made
configurable and its Windows-specific replacement behavior is reviewed for general use.

## Read-only database findings

Both databases returned `ok` from SQLite `PRAGMA integrity_check`.

- Goals database: 15 goals (7 active, 7 completed, 1 cancelled).
- Monitoring database: 8 jobs (4 cancelled, 4 completed, 0 active), 10 plan-progress rows, and 0 pending replan suggestions.
- WhatsApp notification event history: 4 rows (2 recorded SENT and 2 FAILED). SENT is the application's provider-acceptance state and does not confirm handset receipt.

Addresses, coordinates, recipient numbers, and notification preference values were not displayed. Database access was read-only.

## Security and Git snapshot

The project-root `.env` exists and is ignored. Its values were not displayed. `.env.example` contains blank secret placeholders. The tracked-file check found no `.env`, SQLite database, raw workbook, or joblib artifact. `.gitignore` excludes these local files, as well as Streamlit secrets.

At the audit snapshot:

- Branch: `main`
- Latest commit: `22996ca` (initial commit)
- Working tree: dirty, with 27 modified tracked paths and 16 untracked status records
- Staged files: 0
- The local `origin/main` tracking ref matched the commit (0/0 ahead/behind); the remote was not contacted, so current GitHub synchronization was not independently verified.

## Documentation and demonstration readiness

The README, architecture, methodology, ML, setup, WhatsApp documentation, screenshot
folder, and `DEMO_GUIDE.md` exist. The source Excel files are ignored and must be
obtained manually from the Technion dataset page before retraining. The `.joblib` model
is also ignored pending redistribution clarification. A clean checkout therefore
does not automatically include those local assets.

The retained screenshots provide limited desktop visual evidence for Overview, Plan
with AI, and the Chennai ML panel. The My Plans capture is excluded because it shows
the pre-fix error, and the image named Route Monitoring actually shows Overview.
Responsive behavior, Route Monitoring, route-map rendering, route alternatives, and
the full functional workflow remain unverified. The earlier review report's 319-test
count and Git/database claims were stale and have been replaced with verified audit
results.

## Known limitations and recommended review sequence

1. Do not claim Google Calendar synchronization; appointment parsing and planning are local.
2. The My Plans duration-widget state fix has regression-test coverage. Verify duration
   saving and persistence in a browser before claiming that interaction is browser-
   verified. Capture Route Monitoring and a route map only when genuine, safe evidence
   is available.
3. Use Demo mode for planning demonstration unless Ollama is separately verified.
4. No monitoring job is currently active. Create an explicitly opted-in demonstration job only when intended; do not imply monitoring is currently running.
5. Treat TomTom, Open-Meteo, WhatsApp, and Windows toast delivery as not live-verified.
6. Confirm Technion data/model reuse rights before publishing either workbooks or artifacts.
7. Review modified and untracked Git files before staging. No stage, commit, or push was performed during this audit.

## Local startup

From PowerShell at the LifePilot repository root:

```powershell
.\.venv\Scripts\Activate.ps1
python -m streamlit run app.py
```

The app loads project-root `.env` settings server-side. Keep credentials and local SQLite data private.
