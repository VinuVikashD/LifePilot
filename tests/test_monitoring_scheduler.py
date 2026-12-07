from datetime import datetime, time, timedelta, timezone
import logging
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

from lifepilot.routing.base import GeocodedLocation, RouteRecommendation
from lifepilot.routing.job_store import SQLiteMonitoringJobStore
from lifepilot.routing.scheduler import InAppMonitoringScheduler
from lifepilot.routing.tomtom import TomTomTimeoutError
from lifepilot.routing.worker import WorkerRunSummary
from lifepilot.travel import TravelRouteRequest


NOW = datetime(2026, 11, 4, 9, 0, tzinfo=timezone.utc)
ORIGIN = GeocodedLocation(
    formatted_address="Private origin", latitude=13.01, longitude=80.25,
    user_confirmed=True,
)
DESTINATION = GeocodedLocation(
    formatted_address="Private destination", latitude=12.93, longitude=80.23,
    user_confirmed=True,
)


def _route(duration=30):
    return RouteRecommendation(
        summary="Mock route",
        estimated_duration_minutes=duration,
        distance_kilometers=12.0,
        provider_name="Mock routing provider",
        resolved_origin="Private origin",
        resolved_destination="Private destination",
    )


def _create_job(store, *, now=NOW, next_check_at=None, trip_key=None):
    request = TravelRouteRequest(
        origin="Private origin",
        destination="Private destination",
        requested_time=time(23, 59),
        requested_date=now.date() + timedelta(days=1),
        time_kind="arrival",
        transport_mode="driving",
    )
    return store.create_job(
        opted_in=True,
        origin_confirmed=True,
        destination_confirmed=True,
        request=request,
        origin=ORIGIN,
        destination=DESTINATION,
        initial_recommendation=_route(),
        trip_key=trip_key,
        now=now,
        next_check_at=next_check_at or now,
    )


class MockProvider:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def get_route(self, request, *, origin=None, destination=None):
        self.calls.append((request, origin, destination))
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def _scheduler(store, provider=None, *, run_due_jobs_fn=None, interval=60, clock=None):
    return InAppMonitoringScheduler(
        store,
        interval_seconds=interval,
        settings_loader=lambda: SimpleNamespace(
            tomtom_api_key="configured",
            traffic_notification_cooldown_minutes=30,
        ),
        provider_factory=lambda: provider,
        notifier_factory=lambda: None,
        clock=clock or (lambda: NOW),
        **({"run_due_jobs_fn": run_due_jobs_fn} if run_due_jobs_fn else {}),
    )


def test_scheduler_start_is_idempotent_and_logs_startup(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    store = SQLiteMonitoringJobStore(tmp_path / "jobs.sqlite3")
    ran = Event()
    passes = []

    def fake_run_once(*args, **kwargs):
        passes.append(1)
        ran.set()
        return WorkerRunSummary(0, 0, 0, 0)

    scheduler = _scheduler(store, run_due_jobs_fn=fake_run_once)
    scheduler.start()
    original_thread = scheduler._thread
    scheduler.start()

    assert ran.wait(timeout=2)
    assert scheduler._thread is original_thread
    assert len(passes) == 1
    assert "scheduler started" in caplog.text
    scheduler.stop(join_timeout=2)


def test_scheduler_runs_due_persisted_job_and_commits_next_check(tmp_path):
    store = SQLiteMonitoringJobStore(tmp_path / "jobs.sqlite3")
    job = _create_job(store)
    provider = MockProvider(_route(31))
    scheduler = _scheduler(store, provider)

    summary = scheduler.run_once()
    persisted = store.get_job(job.job_id)

    assert summary.claimed == summary.succeeded == 1
    assert provider.calls == [(job.request, ORIGIN, DESTINATION)]
    assert persisted.last_successful_route == _route(31)
    assert persisted.last_check_status == "suitable"
    assert persisted.last_checked_at == NOW
    assert persisted.next_check_at == NOW + timedelta(seconds=300)


def test_scheduler_skips_paused_and_not_due_jobs_without_provider_calls(tmp_path):
    store = SQLiteMonitoringJobStore(tmp_path / "jobs.sqlite3")
    paused = _create_job(store, trip_key="paused")
    future = _create_job(
        store,
        next_check_at=NOW + timedelta(minutes=1),
        trip_key="future",
    )
    assert store.pause_job(paused.job_id, now=NOW)
    provider = MockProvider(_route())

    summary = _scheduler(store, provider).run_once()

    assert summary.claimed == 0
    assert summary.succeeded == summary.failed == 0
    assert provider.calls == []
    assert store.get_job(paused.job_id).status == "paused"
    assert store.get_job(future.job_id).next_check_at == NOW + timedelta(minutes=1)


def test_one_job_failure_does_not_stop_other_due_jobs(tmp_path):
    store = SQLiteMonitoringJobStore(tmp_path / "jobs.sqlite3")
    failed_job = _create_job(store, trip_key="will-timeout")
    successful_job = _create_job(
        store, trip_key="will-succeed", next_check_at=NOW + timedelta(seconds=1)
    )
    provider = MockProvider(
        TomTomTimeoutError("TomTom route request timed out."),
        _route(32),
    )

    summary = _scheduler(
        store, provider, clock=lambda: NOW + timedelta(seconds=2)
    ).run_once()

    failed_state = store.get_job(failed_job.job_id)
    successful_state = store.get_job(successful_job.job_id)
    assert summary.claimed == 2
    assert summary.failed == summary.succeeded == 1
    assert failed_state.last_check_status == "unavailable"
    assert failed_state.error_category == "timeout"
    assert successful_state.last_check_status == "suitable"
    assert successful_state.last_successful_route == _route(32)
    assert len(provider.calls) == 2


def test_scheduler_recovers_due_active_job_from_database_after_restart(tmp_path):
    database = tmp_path / "jobs.sqlite3"
    first_store = SQLiteMonitoringJobStore(database)
    job = _create_job(first_store)

    # A fresh scheduler/store instance models an application process restart.
    restarted_store = SQLiteMonitoringJobStore(database)
    provider = MockProvider(_route(33))
    summary = _scheduler(restarted_store, provider).run_once()

    persisted = restarted_store.get_job(job.job_id)
    assert summary.claimed == summary.succeeded == 1
    assert provider.calls == [(job.request, ORIGIN, DESTINATION)]
    assert persisted.status == "active"
    assert persisted.last_successful_route == _route(33)
    assert persisted.next_check_at == NOW + timedelta(seconds=300)


def test_scheduler_pass_failure_is_logged_without_sensitive_exception_text(
    tmp_path, caplog
):
    caplog.set_level(logging.ERROR)
    store = SQLiteMonitoringJobStore(tmp_path / "jobs.sqlite3")
    attempted = Event()

    def broken_settings():
        attempted.set()
        raise RuntimeError("private address https://host.invalid/?key=secret")

    scheduler = _scheduler(store)
    scheduler._settings_loader = broken_settings
    scheduler.start()

    assert attempted.wait(timeout=2)
    deadline = monotonic() + 2
    while "pass failed unexpectedly" not in caplog.text and monotonic() < deadline:
        sleep(0.01)
    assert "pass failed unexpectedly" in caplog.text
    assert "private address" not in caplog.text
    assert "secret" not in caplog.text
    assert scheduler._thread is not None and scheduler._thread.is_alive()
    scheduler.stop(join_timeout=2)
