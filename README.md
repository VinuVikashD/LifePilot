# LifePilot

LifePilot is a Streamlit planning dashboard for independent goals, task progress,
deadline-aware schedules, and confirmed travel plans.

## Current capabilities

- **Plan with AI:** deterministic Demo planning or optional local Ollama goal
  understanding. Generated tasks pass local Pydantic validation and can be edited
  before saving.
- **My Plans:** persistent goals, task completion, editable task durations, priorities,
  and date or date-time deadlines. SQLite preserves saved plans and progress.
- **Route Monitoring:** confirmed locations are routed through TomTom when
  `TOMTOM_API_KEY` is configured. Route monitoring, significant-change detection, and
  user-confirmed replanning are persisted locally. The in-app scheduler runs only while
  the Streamlit process is running.
- **Destination weather:** users can request an hourly forecast from Open-Meteo after a
  route is shown. The forecast is on demand, clearly marked LIVE, and does not change a
  route estimate. Open-Meteo's public forecast endpoint does not require an API key for
  this use.
- **Future appointment travel:** on Route Monitoring, appointment date/time and
  destination can be extracted into editable fields. Once origin and destination are
  explicitly confirmed, LifePilot combines TomTom future-departure estimates with
  Open-Meteo hourly forecasts at both ends of the trip. Persistent checks and Windows
  alerts require separate opt-ins and use the existing in-app scheduler. Appointment
  parsing and planning use user-provided details; Google Calendar synchronization is
  not implemented.
- **Chennai Traffic ML Experiment:** Route Monitoring displays the saved Linear
  Regression evaluation and compares it with persistence and Random Forest. The
  historical model is scoped to individual vehicle speed on one Saidapet road section;
  no compatible live vehicle observations are connected, so the app does not show a
  live prediction or convert model output into route duration.

See [future appointment travel analysis and alerts](docs/future-travel.md) for setup,
provider limitations, and scheduler behavior.
See [route maps and WhatsApp alerts](docs/whatsapp-alerts.md) for Meta setup, consent,
template requirements, and local scheduler limitations.

## Windows setup

Use Python 3.13 with a project virtual environment:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

If the project does not already have a `.env` file, copy the blank example without
overwriting one:

```powershell
Copy-Item .env.example .env -NoClobber
```

Add `TOMTOM_API_KEY` to the local `.env` file to enable TomTom routing. The key is
loaded on the server and must not be placed in browser components or committed.
Open-Meteo requires no key for the forecast request used here. Demo planning works
without any provider credentials. Ollama is optional and must be installed separately
with a local model configured in `.env`.

Start the application from this project directory:

```powershell
streamlit run app.py
```

## Validation commands

```powershell
python -m pytest -q
python -m compileall -q app.py lifepilot tests
```

Automated routing and weather tests use mocked responses; they do not make live provider
requests. Use the running app to verify a real TomTom route or to request a live
Open-Meteo forecast.

## Scheduling semantics

A goal's saved date and optional local deadline time are separate from task placement
dates. A date-only deadline uses 11:59 PM in the computer's local timezone. Incomplete
tasks are placed backward from that deadline using shared daily capacity and a default
9:00 AM local planning start; tasks are never shortened. The scheduler's 14-day horizon
for undated goals is only a placement aid and is not saved as a deadline. An overdue or
capacity-infeasible goal is flagged rather than reported as achievable.

## Data, model, and limitations

Personal plans and monitoring jobs are stored in the ignored `.lifepilot` directory.
The app does not reset or replace existing SQLite databases. See
[`docs/setup.md`](docs/setup.md) for local setup and verification steps,
[`docs/architecture.md`](docs/architecture.md) for module boundaries, and
[`docs/methodology.md`](docs/methodology.md) for the ML dataset decision and evaluation
plan.

The trained model and evaluation metadata are stored under `models/ml_traffic/`.
The dashboard shows held-out chronological metrics from saved metadata and handles a
missing or incompatible model artifact without crashing. The artifact is derived from
research trajectories whose redistribution terms are not explicit; check the dataset
terms before publishing it or the source workbooks. Vehicle-speed output remains
separate from route estimates. Existing route-change suggestions use provider estimates
and configured thresholds; the user must confirm any replanning change.
