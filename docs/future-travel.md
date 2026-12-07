# Future appointment travel analysis and alerts

LifePilot can analyze a future appointment after the user enters its date and
arrival time, confirms an origin and destination, and requests a route in the
Route Monitoring page. Appointment phrases such as “I have an interview tomorrow
at 9 AM at TCS Chennai” are parsed only to prefill those editable fields. Missing
origin, destination, date, or time must be supplied by the user.

The initial analysis uses a TomTom arrival-time estimate to choose a candidate
departure, then requests a second TomTom route estimate at that future departure.
Open-Meteo hourly forecasts are requested for the origin near departure and the
destination at arrival. Route duration and weather risk are displayed separately;
weather is not treated as a measure of traffic volume. The recommended departure
subtracts the provider's route duration and the configured safety buffer from the
appointment time. Forecasts are hourly estimates and are unavailable beyond the
provider's supported forecast horizon.

Persistent future checks use the existing SQLite monitoring job store and the
existing in-app scheduler. Creating a job requires the explicit appointment
monitoring opt-in; desktop notifications are a separate opt-in. Checks default
to every 15 minutes. Toasts are sent only when forecast risk worsens, the
recommended departure moves earlier by the configured threshold, or the arrival
target becomes infeasible. Unchanged results do not create alerts.

Future appointment jobs include a **Mark appointment complete** control. Cancelling
or completing a job stops future checks; the worker also completes it at its
configured cutoff.

The in-app scheduler runs only while the Streamlit process is running. Closing
the app stops periodic checks until it is started again. A job preserves its last
successful route and assessment when a provider refresh fails. UI refreshes only
read persisted state and do not issue provider requests.

Configuration defaults (override through the project's `.env` file):

- `FUTURE_TRAVEL_SAFETY_BUFFER_MINUTES=20`
- `FUTURE_APPOINTMENT_CHECK_INTERVAL_SECONDS=900`
- `FUTURE_TRAVEL_RAIN_RISK_PERCENT=40`
- `FUTURE_TRAVEL_DEPARTURE_ALERT_MINUTES=10`

TomTom requires `TOMTOM_API_KEY`; Open-Meteo forecast requests do not require a
key. If either provider cannot produce a needed response, LifePilot displays an
unavailable state and does not invent route, forecast, or traffic data. No ML
traffic prediction is used by this feature.
