# LifePilot demonstration guide

**Suggested duration:** 7–10 minutes
**Audience:** MSc Data Science project review

## Prerequisites and startup

- Windows with the project virtual environment and dependencies installed.
- Optional local configuration in the project-root `.env`. Keep it private; Demo planning does not require credentials.
- The saved Chennai model files under `models/ml_traffic/` are local assets and are not included in the initial Git commit.

From PowerShell, first open the LifePilot repository folder, then run:

```powershell
.\.venv\Scripts\Activate.ps1
python -m streamlit run app.py
```

Choose **Demo** under **Run mode** for offline goal planning. Do not click live route,
weather, manual refresh, or WhatsApp-send controls during an offline demonstration.

## Recommended sequence

| Time | Section | Demonstration |
|---|---|---|
| 0:00–1:00 | **Overview** | Explain the project scope and show the persisted monitoring, replan, task-progress, and next-check summary. Point out the Chennai ML evaluation panel if its local artifacts are available. |
| 1:00–3:00 | **Plan with AI** | Keep Run mode on **Demo**. Enter “Prepare for a technical interview”, set available time, choose **Create my plan**, and review the goal category, suggested tasks, priorities, durations, and remaining time. Edit tasks before saving. Save only if you intend to add a persistent goal to the local goals database. |
| 3:00–5:00 | **My Plans** | Show the saved goal, priority/date, shared schedule, task progress, and controls. The duration-save state fix excludes transient Streamlit `FormSubmitter:` state from workspace-state stashing/restoration while preserving the editable duration values. Regression tests cover this state lifecycle. The old screenshot shows the pre-fix error; no post-fix browser verification of duration saving is available, so capture a fresh screen before presenting a successful save. Show deadline/overdue or infeasible states only if actual saved data contains them. |
| 5:00–7:00 | **Route Monitoring** | Show the travel inputs, persistent-job status and controls, weather/risk sections, and WhatsApp settings. Show the route comparison/map only if a saved successful route with geometry is already available; otherwise skip it rather than request live data. Route calculation and forecast buttons make provider requests, so do not activate them for an offline review. |
| 7:00–8:30 | **Chennai Traffic ML Experiment** | Show the model comparison, chronological held-out metrics, and single-road Saidapet dataset scope. Explain why the live prediction area is unavailable without compatible vehicle observations. |
| 8:30–10:00 | **Wrap-up** | Distinguish the planning pipeline, rule-based risk assessment, and historical ML experiment. State the integration and dataset limitations below. |

## Architecture and technology

- Streamlit provides the interface and page/workspace navigation.
- Python modules separate goal understanding, task planning/editing, scheduling,
  routing, weather, risk assessment, notifications, and ML evaluation.
- Pydantic models validate structured goal, plan, route, and provider data.
- SQLite stores personal goals, task progress, schedules, and opted-in monitoring jobs
  in the local `.lifepilot/` directory.
- The in-app monitoring scheduler polls persisted due jobs while the Streamlit process
  is running. A page refresh only reads persisted state; closing Streamlit stops these
  in-process checks.
- The optional Ollama provider is local. Demo mode uses deterministic rules and needs
  no model or API credential.

## What is live, offline, or not connected

- **Offline-capable:** Demo goal understanding and plan generation; local plan editing,
  persistence, task progress, and scheduling; reading saved ML metadata/model artifacts.
- **TomTom:** confirmed route calculation and monitoring use the configured provider.
  A route calculation or manual refresh is a live request; do not claim current route
  values without a successful provider response.
- **Open-Meteo:** hourly forecast is requested on demand for a travel plan. No forecast
  was fetched for this guide.
- **WhatsApp:** the Cloud API sender and mocked tests exist. The project has a route
  sharing flow that uses the configured approved-template sender; route-sharing
  formatter/sender behavior is covered by mocked tests, but actual route sharing
  delivery was not verified in this review. Automatic TomTom-to-WhatsApp delivery has
  not been verified. Never describe a mocked send as a delivered message.
  The last user-provided template status was “Active – Quality pending”; this status
  was not rechecked in Meta during this phase.
- **Google Calendar:** appointment parsing and planning use user-entered details;
  Google Calendar synchronization is not implemented.
- **ML live inputs:** compatible live vehicle observations are not connected to the
  model. The dashboard must say live ML prediction is unavailable rather than derive
  vehicle features from TomTom or display an invented prediction.

## Chennai vehicle-speed experiment

The saved Linear Regression pipeline was trained from two Technion trajectory
workbooks for one approximately 245 m northbound section at Maraimalai Adigalar
Bridge, Saidapet, Chennai, on 13 February 2014. The combined source contained 112,659
observations; 83,336 examples were retained for the next-recorded-observation
vehicle-speed target. The chronological held-out test metrics recorded in the model
metadata are MAE 2.499863 km/h, RMSE 3.423807 km/h, and R² 0.436690. The persistence
baseline MAE is 3.422546 km/h; Random Forest MAE is 2.502527 km/h.

This is a historical, short-horizon individual-vehicle speed experiment. It is not a
city-wide Chennai forecast, route-duration estimate, day-ahead predictor, or a source
of TomTom traffic values. The local joblib artifact and source workbooks are excluded
from Git pending redistribution-rights clarification. A clean checkout needs the
permitted local assets to show the model as available.

## Suggested viva explanations

- **AI planning:** turns a user goal into structured, editable tasks. Demo mode is
  deterministic; Ollama is an optional local LLM provider.
- **Rule-based risk detection:** interprets actual route/weather evidence and explicit
  thresholds. It does not learn traffic behavior from the vehicle-speed model.
- **ML prediction:** estimates the next observed speed of an individual vehicle from
  compatible vehicle-level inputs. No such live input stream is connected, so the
  trained model is presented as a historical experiment rather than live guidance.
- **Adaptive planning:** a meaningful route change can prompt the user to review a
  revised plan; the user remains in control of applying it.

## Review limitations

### Genuine screenshot evidence

The manually captured images are stored in `docs/review_evidence/screenshots/`.
Numbered copies were added without moving or editing the originals.

| File | What is visible | Limits of this evidence |
|---|---|---|
| `01_overview.png` | Overview landing page, brand, sidebar navigation, Demo information banner, and workspace links/descriptions. | It does not show Overview metrics or the ML panel. A Streamlit help prompt overlays the upper-right. Visual evidence only. |
| `02_plan_with_ai.png` | Demo interview goal, category/priority, task editor, and available/planned/remaining time summary. | The form's upper portion is cropped and a Streamlit help prompt overlays the upper-right. It does not prove edits were saved. |
| `03_my_plans.png` | Historical My Plans page capture with schedule, saved interview plan, progress controls, and duration editor. | Excluded from current evidence because it shows the pre-fix `StreamlitValueAssignmentNotAllowedError` at Save task durations. The original file is retained. |
| `04_route_monitoring.png` | Despite its filename and sidebar selection, the visible page content is Overview metrics and the Chennai ML panel. | Excluded as Route Monitoring evidence; it does not show the Route Monitoring page. The original file is retained. |
| `06_ml_dashboard.png` | Chennai ML experiment panel with Linear Regression availability, held-out metrics, model comparison, dataset scope, and live-prediction-unavailable notice. | Visual evidence only. It does not demonstrate live vehicle inputs or traffic predictions. |

No valid Route Monitoring screenshot or `05_route_map.png` capture is available. There
is also no WhatsApp settings screenshot or smaller-screen capture, so those page visuals
and responsive behavior are not evidenced here. The five unnumbered files
(`overview.png`, `planwithai.png`, `myplan.png`, `route monitoring.png`, and `ml.png`)
are exact duplicates of the corresponding numbered captures. Prefer the numbered names;
exclude the duplicate copies and the stale/mislabeled captures above from the final
review set. All originals remain unchanged on disk.

The images show a light, wide desktop layout and readable primary headings/metrics.
Secondary labels are very pale in several captures, and Streamlit's help prompt overlays
the upper-right area. The error visible in `03_my_plans.png` is from the earlier captured
runtime, before the state-handling fix. The fix in `lifepilot/ui_navigation.py` excludes
transient `FormSubmitter:` widget state from workspace-state stashing/restoration while
preserving editable duration values. Regression tests for that state lifecycle passed
within the latest reported suite of 411 tests. This is automated test evidence only:
the duration-save workflow has not been directly verified in a post-fix browser session.
Screenshots do not prove button behavior, database persistence, provider calls, forecast
retrieval, or message delivery. No external API or message was triggered for these
captures.
