# Local setup

## Requirements

- Windows 11 and Python 3.13 (or a compatible Python version for the pinned
  dependencies)
- Network access to the selected providers for live route or weather requests
- Optional: Ollama and a locally downloaded model for Ollama goal understanding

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
