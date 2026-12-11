# LifePilot architecture and setup notes

## Application flow

- `app.py` selects the Plan with AI, My Plans, or Route Monitoring workspace and
  coordinates presentation and Streamlit session state.
- `lifepilot/goal_understanding.py`, `lifepilot/planning.py`, and `lifepilot/models.py`
  implement deterministic understanding, plan construction, and Pydantic validation.
- `lifepilot/providers/ollama.py` is an optional local model provider. Demo mode does not
  need a model or credentials.
- `lifepilot/goal_store.py` owns SQLite persistence for personal goals, plan task
  progress, daily capacity, and saved schedule entries. Schema upgrades are additive.
- `lifepilot/goal_scheduling.py` places incomplete tasks across active goals according
  to daily capacity, priority, and the saved local deadline date/time.
- `lifepilot/routing/tomtom.py` resolves confirmed locations and calls TomTom Calculate
  Route. `lifepilot/routing/monitoring.py`, `job_store.py`, and `scheduler.py` reuse the
  provider for user-opted-in persistent route monitoring.
- `lifepilot/weather.py` issues an on-demand Open-Meteo forecast request for the
  confirmed destination. It uses only Python's standard library and exposes sanitized
  provider errors.
- `lifepilot/ml_traffic/` validates the saved Chennai vehicle-speed pipeline and
  metadata. `dashboard.py` presents the saved experiment metrics without training;
  `service.py` accepts only the model's compatible individual-vehicle feature schema.
- `lifepilot/risk_engine.py` reports TomTom route estimates, Open-Meteo weather,
  validated vehicle-speed findings, and rule-based appointment feasibility as separate
  evidence. It never converts vehicle speed into route duration or silently changes a
  saved plan or user-confirmed departure.

## Provider boundaries

TomTom is used only when the route workflow is requested and a key is configured.
TomTom's official Calculate Route endpoint supports traffic-aware routing, alternatives,
and requested departure or arrival times. The UI labels these as provider estimates and
does not promise future conditions.

Weather is a separate user-triggered request. The browser does not receive API keys or
coordinates through a custom client component. Weather failures do not discard route
results or start background retries.

Future appointment details are parsed from user-entered goal text and editable form
fields. The project has no Google Calendar API client and does not read from or write to
Google Calendar; appointment planning is local to LifePilot.

Demo plans are local deterministic suggestions and must be read as DEMO. Ollama runs
locally. TomTom routes and Open-Meteo forecasts are marked LIVE only after a successful
provider response.

The Route Monitoring ML panel reads the saved experiment metadata and fitted artifact.
When the artifact is missing or incompatible, it reports that condition and can still
show validated evaluation metadata when available. Prediction availability is separate:
the current app has no compatible live vehicle observation feed, so it reports the
prediction as unavailable and does not invent a sample. Model evaluation and scope are
documented in [`ml_traffic_model.md`](ml_traffic_model.md).

## Local data and privacy

SQLite databases live under `.lifepilot/` and are excluded from source control. The
project does not read or print secrets when displaying provider status. Diagnostic and
UI messages omit API keys and exact coordinate values. The real-time monitoring thread
is process-local; it stops when Streamlit stops. Desktop notifications are separately
opt-in and depend on the signed-in Windows session.

See [`persistent-monitoring.md`](persistent-monitoring.md) and
[`windows-notifications.md`](windows-notifications.md) for those operational details.
