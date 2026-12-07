# Persistent route monitoring

LifePilot runs its persistent monitoring scheduler inside the Streamlit server
process. The scheduler is created through Streamlit's process-wide resource cache,
starts one daemon thread, checks SQLite for due jobs immediately, and then polls
at `MONITORING_SCHEDULER_INTERVAL_SECONDS` (default `60`, allowed `5`–`3600`).
No Task Scheduler task or extra Python package is required.
Passes do not overlap; a slow pass can delay the next poll until it finishes.

Each pass reuses `run_due_jobs()` and the TomTom routing provider. The SQLite
job store's atomic claim lease prevents another scheduler or manually invoked
worker from processing the same job concurrently. Per-job failures are recorded
with a safe retry category and do not stop other claimed jobs. Existing retry
backoff, five-minute job cadence, route comparison thresholds, last successful
route preservation, and notification opt-in/cooldown behavior remain in effect.

Jobs with `active` status and persisted `next_check_at` timestamps are recovered
from the database when the app process starts. Paused, cancelled, completed, and
not-yet-due jobs are skipped. The Streamlit Route monitoring fragment is a
separate read-only view; its refresh interval does not trigger route checks.

## Local setup and verification

1. Set `TOMTOM_API_KEY` in the project-root `.env` file. Keep that file private.
2. Optionally set `MONITORING_SCHEDULER_INTERVAL_SECONDS=60` in `.env`; omit it
   to use the default. Lower values increase polling frequency, not each job's
   own configured `check_interval_seconds` or its retry backoff.
3. From the project directory, launch Streamlit:

   ```powershell
   .\.venv\Scripts\python.exe -m streamlit run app.py
   ```

4. In LifePilot, create a route and explicitly opt in to a persistent monitoring
   job. Leave notification consent disabled if you do not want desktop alerts.
5. Keep the Streamlit server process running. The scheduler performs an immediate
   due-job pass on startup and then polls at the configured interval. Leave the
   page open to see the separate UI refresh display saved state; the scheduler
   itself continues while the server process is running even if the page is idle.
6. Confirm the job's persisted `Last check`, `Last check status`, and `Next check`
   values in the Route monitoring section. `Unavailable` is a recorded attempt,
   not a successful route estimate.

The scheduler never fabricates route or traffic data. A due check requires a
configured TomTom key and a real provider response. Provider failures are stored
as sanitized status and retry information while the last successful route stays
available. Stopping the Streamlit server stops in-app checks; restarting it
recovers active jobs from the same `.lifepilot/monitoring.sqlite3` database.
