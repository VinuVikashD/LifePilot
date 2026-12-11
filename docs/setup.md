# Local setup

## Requirements

- Windows 11 and Python 3.13 (or a compatible Python version for the pinned
  dependencies)
- Network access to the selected providers for live route or weather requests
- Optional: Ollama and a locally downloaded model for Ollama goal understanding
- The Chennai ML panel uses the saved files under `models/ml_traffic/`. Its trained
  pipeline requires the ML dependencies declared in `requirements.txt`; no training
  runs when the app starts or when the panel renders.

## Create and activate the virtual environment

Run from the project folder in PowerShell:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Copy `.env.example` only if a project `.env` file does not already exist:

```powershell
Copy-Item .env.example .env -NoClobber
```

Edit `.env` locally to configure `TOMTOM_API_KEY`. Do not paste the key into source
files, browser code, screenshots, or test fixtures. The Open-Meteo forecast request
does not use a key. Do not commit `.env`; it is excluded by `.gitignore`.

## Start and verify

```powershell
streamlit run app.py
```

Use **Plan with AI** to create and save a goal, **My Plans** to edit a deadline or task
duration, and **Route Monitoring** to request a confirmed TomTom route. After a route
has been returned, choose **Check destination weather forecast** to make an on-demand
Open-Meteo request.

Demo and Ollama plans are clearly identified; a LIVE badge is shown only after a real
provider response. No weather request is made until the user clicks its button.

On Route Monitoring, **Chennai Traffic ML Experiment** reads the saved metadata and
pipeline. If metadata is present but the joblib artifact is missing, held-out evaluation
metrics remain visible with a model-unavailable notice. If metadata or dependencies are
missing, the panel gives a safe unavailable message. The experiment is historical
Saidapet vehicle-speed research data; the application currently has no compatible live
vehicle observation feed, and the panel must report live prediction unavailable. It
does not generate example predictions, query TomTom for model features, or retrain.

### ML dataset and saved artifact

The model's source is the [Technion mixed-traffic trajectory dataset](https://toledo.net.technion.ac.il/mixed-traffic-trajectory-data/).
To reproduce training, manually download these two workbooks from that page and place
them in `data/raw/technion/`:

- `ChennaiTrajectoryData2.45-3.00PM.xlsx`
- `ChennaiTrajectoryData3.00-3.15PM.xlsx`

The dataset page and its data guide do not state an explicit redistribution license.
Confirm reuse rights before sharing the workbooks. The raw-data directory is ignored
by Git.

The saved pipeline is expected at
`models/ml_traffic/chennai_vehicle_speed_pipeline.joblib`, with evaluation/schema
metadata at `models/ml_traffic/metadata.json`. The `.joblib` artifact is excluded from
Git pending clarification of dataset-derived model redistribution rights. A clean
checkout therefore needs a permitted local copy of the artifact and metadata to show
the model as available. Both files are present in the current local project workspace,
but neither is part of the initial Git commit. The dashboard uses `load_speed_metadata()` and
`load_speed_model()`; it does not retrain during startup or rendering. If the joblib
artifact is missing but metadata exists, evaluation information can still be shown.

Workbook loading/training uses Python 3.13 with pandas, NumPy, scikit-learn, joblib,
and openpyxl. NumPy and pandas are direct requirements because ML preprocessing and
feature code imports them directly. Install the declared project dependencies with:

```powershell
python -m pip install -r requirements.txt
```

Retraining also requires the original two Excel files and writes the model and metadata under `models/ml_traffic/`:

```powershell
.venv\Scripts\python.exe -m lifepilot.ml_traffic.training
```

Do not run that command for normal app startup. It creates or replaces local model
artifacts and does not download the dataset.

Appointment date/time extraction is based on user-entered goal text and editable form
fields. LifePilot does not synchronize appointments with Google Calendar.

## Tests and compilation

```powershell
python -m pytest -q
python -m compileall -q app.py lifepilot tests
```

The automated external-provider tests inject mocked HTTP responses. They do not call
TomTom or Open-Meteo. A live request can only be checked manually from the running app.

## Local persistent data

Personal goal and monitoring SQLite files are under `.lifepilot/`. The app applies
additive schema migrations and does not reset existing database records. Back up the
database files before manually altering their schema.
