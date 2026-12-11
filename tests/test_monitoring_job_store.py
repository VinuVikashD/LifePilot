"""SQLite persistence and worker tests; routing is mocked throughout."""

from datetime import date, datetime, time, timedelta, timezone
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from lifepilot.routing.base import GeocodedLocation, RouteAlternative, RouteRecommendation
from lifepilot.routing.job_store import (
    SQLiteMonitoringJobStore,
    default_monitoring_database_path,
)
from lifepilot.routing.monitoring import TrafficMonitoringThresholds
from lifepilot.routing.tomtom import TomTomTimeoutError
from lifepilot.routing.worker import run_due_jobs
from lifepilot.routing import worker as worker_module
from lifepilot.travel import TravelRouteRequest
from lifepilot.goal_understanding import understand_goal
from lifepilot.models import ActionPlan
from lifepilot.planning import create_plan, plan_task_items, with_route_estimate


NOW = datetime(2026, 10, 23, 8, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
ORIGIN = GeocodedLocation(
    formatted_address="Private origin", latitude=13.01, longitude=80.25,
    user_confirmed=True,
)
DESTINATION = GeocodedLocation(
    formatted_address="Private destination", latitude=12.93, longitude=80.23,
    user_confirmed=True,
)


def _request(now=NOW):
    local = now.astimezone()
    return TravelRouteRequest(
        origin="Private origin",
        destination="Private destination",
        requested_time=(local + timedelta(hours=3)).time().replace(second=0, microsecond=0),
        requested_date=local.date(),
        time_kind="arrival",
        transport_mode="driving",
    )


def _route(duration=30):
    return RouteRecommendation(
        summary="A route estimate",
        estimated_duration_minutes=duration,
        distance_kilometers=12.0,
        provider_name="Mock routing provider",
        resolved_origin="Private origin",
        resolved_destination="Private destination",
    )


def _store(tmp_path):
    return SQLiteMonitoringJobStore(tmp_path / "monitoring.sqlite3")


def test_ui_and_worker_share_project_local_monitoring_database_path():
    expected = Path(worker_module.__file__).resolve().parents[2] / ".lifepilot" / "monitoring.sqlite3"
    assert default_monitoring_database_path() == expected
    assert worker_module.default_monitoring_database_path() == expected


def _create(store, *, now=NOW, **kwargs):
    return store.create_job(
        opted_in=kwargs.pop("opted_in", True),
        origin_confirmed=kwargs.pop("origin_confirmed", True),
        destination_confirmed=kwargs.pop("destination_confirmed", True),
        request=_request(now),
        origin=ORIGIN,
        destination=DESTINATION,
        now=now,
        next_check_at=kwargs.pop("next_check_at", now),
        **kwargs,
    )


def _original_plan_context(route_minutes=30, available_minutes=120):
    understanding = understand_goal("I need to travel to my appointment by 3 PM")
    goal = with_route_estimate(understanding, route_minutes)
    return goal, create_plan(goal, time_available_minutes=available_minutes)


class MockProvider:
    def __init__(self, route=None, error=None):
        self.route = route
        self.error = error
        self.calls = []

    def get_route(self, request, *, origin=None, destination=None):
        self.calls.append((request, origin, destination))
        if self.error:
            raise self.error
        return self.route


def test_job_persists_request_confirmed_endpoints_thresholds_and_aware_timestamps(tmp_path):
    store = _store(tmp_path)
    job = _create(
        store,
        thresholds=TrafficMonitoringThresholds(duration_increase_minutes=8),
        initial_recommendation=_route(),
        initial_arrival_feasible=True,
    )

    reopened = SQLiteMonitoringJobStore(tmp_path / "monitoring.sqlite3")
    loaded = reopened.get_job(job.job_id)

    assert loaded is not None
    assert loaded.request == job.request
    assert loaded.origin == ORIGIN
    assert loaded.destination == DESTINATION
    assert loaded.thresholds.duration_increase_minutes == 8
    assert loaded.last_successful_route == _route()
    assert loaded.last_arrival_feasible is True
    assert loaded.created_at.tzinfo is not None
    assert loaded.next_check_at.tzinfo is not None


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"opted_in": False}, "Explicit opt-in"),
        ({"origin_confirmed": False}, "Confirm both"),
        ({"destination_confirmed": False}, "Confirm both"),
    ],
)
def test_job_requires_opt_in_and_confirmation(tmp_path, kwargs, message):
    with pytest.raises(ValueError, match=message):
        _create(_store(tmp_path), **kwargs)


def test_job_rejects_naive_scheduling_timestamps(tmp_path):
    with pytest.raises(ValueError, match="timezone"):
        _create(_store(tmp_path), next_check_at=datetime(2026, 10, 23, 8))


def test_job_lifecycle_supports_pause_resume_cancel_and_listing(tmp_path):
    store = _store(tmp_path)
    job = _create(store)

    assert store.pause_job(job.job_id, now=NOW)
    assert store.get_job(job.job_id).status == "paused"
    assert store.claim_due_jobs(now=NOW) == []
    assert store.resume_job(job.job_id, now=NOW + timedelta(minutes=1))
    resumed = store.get_job(job.job_id)
    assert resumed.status == "active"
    assert resumed.next_check_at == NOW + timedelta(minutes=1)
    assert store.cancel_job(job.job_id, now=NOW + timedelta(minutes=2))
    assert store.get_job(job.job_id).status == "cancelled"
    assert store.list_jobs(include_cancelled=False) == []


def test_same_confirmed_trip_key_returns_existing_job_and_cutoff_is_persisted(tmp_path):
    store = _store(tmp_path)
    first = _create(
        store,
        trip_key="trip-digest",
        cutoff_at=NOW + timedelta(hours=2),
    )
    duplicate = _create(
        store,
        trip_key="trip-digest",
        cutoff_at=NOW + timedelta(hours=1),
    )

    assert duplicate.job_id == first.job_id
    assert store.find_job_for_trip("trip-digest").job_id == first.job_id
    assert store.find_job_for_trip("trip-digest").cutoff_at == (
        NOW + timedelta(hours=2)
    ).astimezone(timezone.utc)

    assert store.pause_job(first.job_id, now=NOW)
    assert store.find_job_for_trip("trip-digest").status == "paused"
    assert store.cancel_job(first.job_id, now=NOW)
    assert store.find_job_for_trip("trip-digest") is None
    assert store.find_job_for_trip("trip-digest", include_inactive=True).status == "cancelled"


def test_due_claim_is_atomic_and_duplicate_worker_cannot_claim_same_job(tmp_path):
    path = tmp_path / "monitoring.sqlite3"
    first_worker_store = SQLiteMonitoringJobStore(path)
    second_worker_store = SQLiteMonitoringJobStore(path)
    job = _create(first_worker_store)

    first_claim = first_worker_store.claim_due_jobs(now=NOW)
    second_claim = second_worker_store.claim_due_jobs(now=NOW)

    assert [item[0].job_id for item in first_claim] == [job.job_id]
    assert second_claim == []


def test_not_due_jobs_are_not_claimed(tmp_path):
    store = _store(tmp_path)
    _create(store, next_check_at=NOW + timedelta(minutes=1))

    assert store.claim_due_jobs(now=NOW) == []


def test_worker_persists_success_and_schedules_next_check(tmp_path):
    store = _store(tmp_path)
    job = _create(store, initial_recommendation=_route(30))
    provider = MockProvider(route=_route(31))

    summary = run_due_jobs(
        store, provider, now=lambda: NOW, limit=5
    )
    persisted = store.get_job(job.job_id)

    assert summary.claimed == summary.succeeded == 1
    assert summary.failed == summary.completed == 0
    assert provider.calls == [(job.request, ORIGIN, DESTINATION)]
    assert persisted.last_successful_route == _route(31)
    assert persisted.previous_duration_minutes == 30
    assert persisted.latest_duration_minutes == 31
    assert persisted.duration_change_minutes == 1
    assert persisted.duration_change_percent == 3.3
    assert persisted.significant_duration_increase is False
    assert persisted.last_check_status == "suitable"
    assert persisted.last_checked_at == NOW
    assert persisted.error_category is None
    assert persisted.next_check_at == NOW + timedelta(seconds=300)


def test_worker_sends_opted_in_whatsapp_traffic_alert_for_regular_route_job(tmp_path):
    store = _store(tmp_path)
    baseline = _route(60)
    job = _create(store, initial_recommendation=baseline)
    store.save_whatsapp_preferences(
        recipient_number="+919876543210", enabled=True, consent_confirmed=True,
        recipient_verified=True, weather_enabled=False, traffic_enabled=True,
        appointments_enabled=True, cooldown_minutes=60, now=NOW,
    )
    faster_alternative = RouteAlternative(
        label="Alternative 1", estimated_duration_minutes=54,
        distance_kilometers=10.8,
    )
    refreshed = _route(70).model_copy(update={"alternatives": [faster_alternative]})

    class FakeWhatsAppSender:
        config = SimpleNamespace(is_configured=True, recipient_number=None)

        def __init__(self):
            self.messages = []

        def send(self, recipient, message):
            self.messages.append((recipient, message))
            return SimpleNamespace(provider_message_id="wamid.mock")

    sender = FakeWhatsAppSender()
    summary = run_due_jobs(
        store,
        MockProvider(route=refreshed),
        now=lambda: NOW,
        whatsapp_sender=sender,
    )

    assert summary.succeeded == 1
    assert summary.notifications_submitted == 1
    assert len(sender.messages) == 1
    assert sender.messages[0][0] == "919876543210"
    assert "70 minutes, up from 60 minutes" in sender.messages[0][1]
    assert "Alternative 1" in sender.messages[0][1]
    latest = store.latest_whatsapp_notification(job.job_id)
    assert latest["category"] == "traffic"
    assert latest["status"] == "SENT"


def test_additive_whatsapp_diagnostic_migration_preserves_existing_events(tmp_path):
    database = tmp_path / "pre-diagnostics.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute(
            """CREATE TABLE whatsapp_notification_events (
                event_id TEXT PRIMARY KEY,job_id TEXT NOT NULL,category TEXT NOT NULL,
                signature TEXT NOT NULL,status TEXT NOT NULL,attempted_at TEXT NOT NULL,
                accepted_at TEXT,error_category TEXT,provider_message_id TEXT,
                provider_status_code INTEGER
            )"""
        )
        connection.execute(
            """INSERT INTO whatsapp_notification_events VALUES
               ('legacy-event','legacy-job','traffic','legacy-signature','SENT',
                '2026-12-10T09:00:00+00:00','2026-12-10T09:00:00+00:00',NULL,
                'wamid.legacy',200)"""
        )

    store = SQLiteMonitoringJobStore(database)
    legacy = store.latest_whatsapp_notification("legacy-job")
    assert legacy["status"] == "SENT"
    assert legacy["provider_status_code"] == 200
    assert legacy["provider_error_code"] is None
    assert legacy["provider_error_detail"] is None

    store.record_whatsapp_notification(
        "new-job", "traffic", "safe-signature", status="FAILED", now=NOW,
        error_category="authentication_failed", provider_status_code=401,
        provider_error_code=190, provider_error_subcode=463,
        provider_error_type="OAuthException", provider_error_detail="Expired session.",
    )
    new_event = store.latest_whatsapp_notification("new-job")
    assert new_event["provider_error_code"] == 190
    assert new_event["provider_error_subcode"] == 463
    assert new_event["provider_error_type"] == "OAuthException"
    assert new_event["provider_error_detail"] == "Expired session."


def test_worker_initial_route_is_not_marked_suitable_when_arrival_is_infeasible(tmp_path):
    store = _store(tmp_path)
    job = _create(store)
    provider = MockProvider(route=_route(240))

    summary = run_due_jobs(store, provider, now=lambda: NOW)
    persisted = store.get_job(job.job_id)

    assert summary.succeeded == 1
    assert provider.calls == [(job.request, ORIGIN, DESTINATION)]
    assert persisted.last_successful_route == _route(240)
    assert persisted.last_arrival_feasible is False
    assert persisted.last_check_status == "replan"


def test_worker_failure_preserves_last_success_and_persists_sanitized_retry_state(tmp_path):
    store = _store(tmp_path)
    original = _route(30)
    job = _create(store, initial_recommendation=original)
    first_success = run_due_jobs(
        store, MockProvider(route=_route(45)), now=lambda: NOW
    )
    assert first_success.succeeded == 1

    failure_time = NOW + timedelta(seconds=300)
    provider = MockProvider(
        error=TomTomTimeoutError(
            "Timeout for https://example.invalid/?key=secret at 13.123456,80.123456"
        )
    )

    summary = run_due_jobs(store, provider, now=lambda: failure_time)
    persisted = store.get_job(job.job_id)
    database_text = (tmp_path / "monitoring.sqlite3").read_bytes()

    assert summary.claimed == summary.failed == 1
    assert summary.succeeded == 0
    assert provider.calls == [(job.request, ORIGIN, DESTINATION)]
    assert persisted.last_successful_route == _route(45)
    assert persisted.previous_duration_minutes == 30
    assert persisted.latest_duration_minutes == 45
    assert persisted.duration_change_minutes == 15
    assert persisted.duration_change_percent == 50.0
    assert persisted.significant_duration_increase is True
    assert persisted.last_check_status == "unavailable"
    assert persisted.last_checked_at == failure_time
    assert persisted.error_category == "timeout"
    assert persisted.retry_count == 1
    assert persisted.retry_after == failure_time + timedelta(seconds=300)
    assert persisted.next_check_at == persisted.retry_after
    assert b"secret" not in database_text
    assert b"13.123456" not in database_text
    assert b"example.invalid" not in database_text


class MockNotifier:
    def __init__(self, error=None):
        self.events = []
        self.error = error

    def send(self, event):
        self.events.append(event)
        if self.error:
            raise self.error


def test_notification_consent_is_off_by_default_and_persists_when_opted_in(tmp_path):
    store = _store(tmp_path)
    disabled = _create(store)
    enabled = _create(store, notifications_enabled=True)

    assert disabled.notifications_enabled is False
    assert enabled.notifications_enabled is True
    assert store.get_job(enabled.job_id).notifications_enabled is True

    assert store.set_notifications_enabled(disabled.job_id, True)
    assert store.get_job(disabled.job_id).notifications_enabled is True
    assert store.set_notifications_enabled(disabled.job_id, False)
    assert store.get_job(disabled.job_id).notifications_enabled is False


def test_notification_deduplication_and_cooldown_are_persisted(tmp_path):
    store = _store(tmp_path)
    job = _create(store, notifications_enabled=True)
    signature = "safe-event-digest"

    assert store.notification_permitted(
        job.job_id, signature, now=NOW, cooldown_minutes=30
    )
    assert store.record_notification_sent(job.job_id, signature, now=NOW)
    assert not store.notification_permitted(
        job.job_id, signature, now=NOW + timedelta(minutes=15), cooldown_minutes=30
    )
    assert not store.notification_permitted(
        job.job_id, signature, now=NOW + timedelta(minutes=29), cooldown_minutes=30
    )
    assert not store.notification_permitted(
        job.job_id, signature, now=NOW + timedelta(minutes=30), cooldown_minutes=30
    )
    assert not store.notification_permitted(
        job.job_id, "different-alert", now=NOW + timedelta(minutes=15), cooldown_minutes=30
    )
    assert store.notification_permitted(
        job.job_id, "different-alert", now=NOW + timedelta(minutes=30), cooldown_minutes=30
    )


def test_worker_sends_alert_only_with_consent_and_deduplicates(tmp_path):
    store = _store(tmp_path)
    job = _create(
        store, notifications_enabled=True, initial_recommendation=_route(30)
    )
    notifier = MockNotifier()

    first = run_due_jobs(
        store, MockProvider(route=_route(45)), now=lambda: NOW,
        notifier=notifier, notification_cooldown_minutes=30,
    )
    assert first.notifications_submitted == 1
    assert len(notifier.events) == 1
    assert store.get_job(job.job_id).last_successful_route == _route(45)

    store.get_job(job.job_id)
    # A repeated significant increase remains the same alert condition, even
    # after the cooldown window has passed.
    second_time = NOW + timedelta(minutes=40)
    second = run_due_jobs(
        store, MockProvider(route=_route(60)), now=lambda: second_time,
        notifier=notifier, notification_cooldown_minutes=30,
    )
    assert second.succeeded == 1
    assert second.notifications_submitted == 0
    assert len(notifier.events) == 1
    assert store.get_job(job.job_id).significant_duration_increase is True


def test_significant_route_change_persists_one_pending_review_suggestion(tmp_path):
    store = _store(tmp_path)
    original_goal, original_plan = _original_plan_context()
    job = _create(
        store,
        initial_recommendation=_route(30),
        original_goal_understanding=original_goal,
        original_plan=original_plan,
        planning_mode="Demo mode",
    )

    summary = run_due_jobs(
        store, MockProvider(route=_route(45)), now=lambda: NOW
    )
    persisted = store.get_job(job.job_id)
    suggestions = store.list_replan_suggestions(job.job_id)

    assert summary.succeeded == 1
    assert persisted.original_goal_understanding == original_goal
    assert persisted.original_plan == original_plan
    assert persisted.replan_condition_active is True
    assert len(suggestions) == 1
    assert suggestions[0].status == "pending"
    assert suggestions[0].previous_duration_minutes == 30
    assert suggestions[0].latest_duration_minutes == 45
    assert suggestions[0].duration_change_minutes == 15
    assert suggestions[0].revised_plan is None


def test_insignificant_and_failed_checks_do_not_create_replan_suggestions(tmp_path):
    store = _store(tmp_path)
    original_goal, original_plan = _original_plan_context()
    job = _create(
        store,
        initial_recommendation=_route(30),
        original_goal_understanding=original_goal,
        original_plan=original_plan,
    )

    small_change = run_due_jobs(
        store, MockProvider(route=_route(32)), now=lambda: NOW
    )
    assert small_change.succeeded == 1
    assert store.list_replan_suggestions(job.job_id) == []
    assert store.get_job(job.job_id).replan_condition_active is False

    failed = run_due_jobs(
        store,
        MockProvider(error=TomTomTimeoutError("route request timed out")),
        now=lambda: NOW + timedelta(seconds=300),
    )
    assert failed.failed == 1
    assert store.list_replan_suggestions(job.job_id) == []
    assert store.get_job(job.job_id).replan_condition_active is False


def test_replan_is_saved_only_after_explicit_accept_and_keeps_original_plan(tmp_path):
    store = _store(tmp_path)
    original_goal, original_plan = _original_plan_context()
    job = _create(
        store,
        initial_recommendation=_route(30),
        original_goal_understanding=original_goal,
        original_plan=original_plan,
    )
    run_due_jobs(store, MockProvider(route=_route(45)), now=lambda: NOW)
    suggestion = store.list_replan_suggestions(job.job_id)[0]

    assert suggestion.status == "pending"
    assert suggestion.revised_plan is None

    revised_goal = with_route_estimate(
        store.get_job(job.job_id).original_goal_understanding,
        suggestion.latest_duration_minutes,
    )
    revised_plan = create_plan(
        revised_goal, time_available_minutes=original_plan.available_minutes
    )
    accepted_at = NOW + timedelta(minutes=1)
    assert store.accept_replan_suggestion(
        job.job_id, suggestion.suggestion_id, revised_plan, now=accepted_at
    )

    reopened = SQLiteMonitoringJobStore(tmp_path / "monitoring.sqlite3")
    persisted = reopened.get_job(job.job_id)
    revision = reopened.list_replan_suggestions(job.job_id)[0]
    assert revision.status == "accepted"
    assert revision.revised_plan == revised_plan
    assert revision.revised_plan_created_at == accepted_at
    assert persisted.original_plan == original_plan
    assert revision.revised_plan.total_estimated_minutes <= revision.revised_plan.available_minutes
    assert persisted.active_plan_version == suggestion.suggestion_id


def test_plan_progress_persists_and_stays_separate_by_plan_version(tmp_path):
    store = _store(tmp_path)
    original_goal, original_plan = _original_plan_context()
    job = _create(
        store,
        initial_recommendation=_route(30),
        original_goal_understanding=original_goal,
        original_plan=original_plan,
    )
    run_due_jobs(store, MockProvider(route=_route(45)), now=lambda: NOW)
    suggestion = store.list_replan_suggestions(job.job_id)[0]
    revised_plan = create_plan(
        with_route_estimate(original_goal, 45),
        time_available_minutes=original_plan.available_minutes,
    )
    store.accept_replan_suggestion(job.job_id, suggestion.suggestion_id, revised_plan)

    original_task_id = plan_task_items(original_plan)[0][0]
    revised_deferred_task_id = next(
        task_id
        for task_id, _, status in plan_task_items(revised_plan)
        if status == "deferred"
    )
    store.set_task_completed(job.job_id, "original", original_task_id, True, now=NOW)
    store.set_task_completed(
        job.job_id, suggestion.suggestion_id, revised_deferred_task_id, True, now=NOW
    )
    reopened = SQLiteMonitoringJobStore(tmp_path / "monitoring.sqlite3")

    assert reopened.get_completed_task_ids(job.job_id, "original") == {original_task_id}
    assert reopened.get_completed_task_ids(job.job_id, suggestion.suggestion_id) == {
        revised_deferred_task_id
    }
    reopened.reset_plan_progress(job.job_id, "original")
    assert reopened.get_completed_task_ids(job.job_id, "original") == set()
    assert reopened.get_completed_task_ids(job.job_id, suggestion.suggestion_id) == {
        revised_deferred_task_id
    }


def test_progress_rejects_task_from_another_plan_version(tmp_path):
    store = _store(tmp_path)
    original_goal, original_plan = _original_plan_context()
    job = _create(
        store,
        initial_recommendation=_route(30),
        original_goal_understanding=original_goal,
        original_plan=original_plan,
    )

    with pytest.raises(ValueError, match="does not belong"):
        store.set_task_completed(job.job_id, "original", "missing:99", True)


def test_legacy_monitoring_progress_migrates_to_stable_task_ids(tmp_path):
    store = _store(tmp_path)
    original_goal, original_plan = _original_plan_context()
    job = _create(
        store,
        initial_recommendation=_route(30),
        original_goal_understanding=original_goal,
        original_plan=original_plan,
    )
    legacy = original_plan.model_dump(mode="json")
    for group in (legacy["goal"]["tasks"], legacy["tasks"], legacy["deferred_tasks"]):
        for task in group:
            task.pop("task_id")
    with store._connect() as connection:
        connection.execute(
            "UPDATE monitoring_jobs SET original_plan_json=? WHERE job_id=?",
            (json.dumps(legacy), job.job_id),
        )
        connection.execute(
            """INSERT INTO monitoring_plan_progress
               (job_id,plan_version_id,task_id,completed,updated_at)
               VALUES (?,?,?,?,?)""",
            (job.job_id, "original", "planned:0", 1, NOW.isoformat()),
        )

    upgraded = SQLiteMonitoringJobStore(tmp_path / "monitoring.sqlite3")
    with upgraded._connect() as connection:
        plan_row = connection.execute(
            "SELECT original_plan_json FROM monitoring_jobs WHERE job_id=?",
            (job.job_id,),
        ).fetchone()
    upgraded_plan = ActionPlan.model_validate_json(plan_row["original_plan_json"])
    stable_task_id = upgraded_plan.tasks[0].task_id

    assert upgraded.get_completed_task_ids(job.job_id, "original") == {stable_task_id}


def test_dismissed_suggestion_stays_dismissed_until_recovery_then_new_event_can_appear(tmp_path):
    store = _store(tmp_path)
    original_goal, original_plan = _original_plan_context()
    job = _create(
        store,
        initial_recommendation=_route(30),
        original_goal_understanding=original_goal,
        original_plan=original_plan,
    )
    run_due_jobs(store, MockProvider(route=_route(45)), now=lambda: NOW)
    first = store.list_replan_suggestions(job.job_id)[0]
    assert store.dismiss_replan_suggestion(job.job_id, first.suggestion_id, now=NOW)

    # Still above threshold on the next successful comparison: no duplicate event.
    run_due_jobs(
        store,
        MockProvider(route=_route(60)),
        now=lambda: NOW + timedelta(seconds=300),
    )
    assert [item.status for item in store.list_replan_suggestions(job.job_id)] == [
        "dismissed"
    ]

    # A successful unchanged estimate clears the condition; a later rise is new.
    run_due_jobs(
        store,
        MockProvider(route=_route(60)),
        now=lambda: NOW + timedelta(seconds=600),
    )
    assert store.get_job(job.job_id).replan_condition_active is False
    run_due_jobs(
        store,
        MockProvider(route=_route(67)),
        now=lambda: NOW + timedelta(seconds=900),
    )
    suggestions = store.list_replan_suggestions(job.job_id)
    assert [item.status for item in suggestions] == ["dismissed", "pending"]


def test_successful_recovery_resets_alert_condition_for_a_later_increase(tmp_path):
    store = _store(tmp_path)
    job = _create(
        store, notifications_enabled=True, initial_recommendation=_route(30)
    )
    notifier = MockNotifier()

    first = run_due_jobs(
        store, MockProvider(route=_route(45)), now=lambda: NOW,
        notifier=notifier, notification_cooldown_minutes=30,
    )
    assert first.notifications_submitted == 1
    assert store.get_job(job.job_id).last_notification_signature is not None

    recovery_time = NOW + timedelta(seconds=300)
    recovery = run_due_jobs(
        store, MockProvider(route=_route(45)), now=lambda: recovery_time,
        notifier=notifier, notification_cooldown_minutes=30,
    )
    recovered = store.get_job(job.job_id)
    assert recovery.succeeded == 1
    assert recovered.significant_duration_increase is False
    assert recovered.last_notification_signature is None
    assert len(notifier.events) == 1

    later_time = NOW + timedelta(minutes=40)
    later = run_due_jobs(
        store, MockProvider(route=_route(50)), now=lambda: later_time,
        notifier=notifier, notification_cooldown_minutes=30,
    )
    assert later.notifications_submitted == 1
    assert len(notifier.events) == 2


def test_notification_failure_keeps_successful_route_and_is_sanitized(tmp_path):
    store = _store(tmp_path)
    job = _create(
        store, notifications_enabled=True, initial_recommendation=_route(30)
    )
    notifier = MockNotifier(
        RuntimeError("secret key, https://private.invalid, address and exact coordinates")
    )

    summary = run_due_jobs(
        store, MockProvider(route=_route(45)), now=lambda: NOW, notifier=notifier
    )
    persisted = store.get_job(job.job_id)

    assert summary.succeeded == 1
    assert summary.notification_failures == 1
    assert persisted.last_successful_route == _route(45)
    assert persisted.error_category is None
    assert persisted.notification_error_category == "delivery_failed"
    assert "secret" not in str(persisted)


def test_worker_never_notifies_without_explicit_notification_consent(tmp_path):
    store = _store(tmp_path)
    _create(store, initial_recommendation=_route(30))
    notifier = MockNotifier()

    summary = run_due_jobs(
        store, MockProvider(route=_route(45)), now=lambda: NOW, notifier=notifier
    )

    assert summary.succeeded == 1
    assert summary.notifications_submitted == 0
    assert notifier.events == []


def test_worker_without_provider_records_missing_key_without_sensitive_details(tmp_path):
    store = _store(tmp_path)
    original = _route()
    job = _create(store, initial_recommendation=original)

    summary = run_due_jobs(store, None, now=lambda: NOW)
    persisted = store.get_job(job.job_id)

    assert summary.claimed == summary.failed == 1
    assert summary.succeeded == summary.completed == 0
    assert persisted.last_checked_at == NOW
    assert persisted.last_check_status == "unavailable"
    assert persisted.error_category == "missing_api_key"
    assert persisted.retry_count == 1
    assert persisted.retry_after == NOW + timedelta(seconds=300)
    assert persisted.next_check_at == persisted.retry_after
    assert persisted.last_successful_route == original


def test_worker_entry_point_without_credentials_persists_failure_without_provider_call(
    tmp_path, monkeypatch, capsys
):
    database = tmp_path / "monitoring.sqlite3"
    store = SQLiteMonitoringJobStore(database)
    now = datetime.now().astimezone()
    request = TravelRouteRequest(
        origin="Private origin",
        destination="Private destination",
        requested_time=time(23, 59),
        requested_date=now.date() + timedelta(days=1),
        time_kind="arrival",
        transport_mode="driving",
    )
    job = store.create_job(
        opted_in=True,
        origin_confirmed=True,
        destination_confirmed=True,
        request=request,
        origin=ORIGIN,
        destination=DESTINATION,
        initial_recommendation=_route(),
        now=now,
        next_check_at=now - timedelta(seconds=1),
    )

    monkeypatch.setattr(
        worker_module,
        "load_settings",
        lambda: SimpleNamespace(tomtom_api_key=None),
    )
    monkeypatch.setattr(
        worker_module,
        "get_routing_provider",
        lambda: pytest.fail("Provider factory must not run without credentials"),
    )

    exit_code = worker_module.main(["--database", str(database)])
    output = capsys.readouterr().out
    persisted = store.get_job(job.job_id)

    assert exit_code == 0  # Handled provider absence is summarized, not fatal.
    assert "claimed=1 succeeded=0 failed=1 completed=0" in output
    assert persisted.last_check_status == "unavailable"
    assert persisted.error_category == "missing_api_key"
    assert persisted.last_successful_route == _route()
    assert persisted.last_checked_at is not None


def test_worker_completes_expired_job_without_calling_provider(tmp_path):
    store = _store(tmp_path)
    local = NOW.astimezone()
    request = TravelRouteRequest(
        origin="Private origin", destination="Private destination",
        requested_time=(local - timedelta(minutes=1)).time(),
        requested_date=local.date(), time_kind="departure", transport_mode="driving",
    )
    job = store.create_job(
        opted_in=True, origin_confirmed=True, destination_confirmed=True,
        request=request, origin=ORIGIN, destination=DESTINATION,
        now=NOW, next_check_at=NOW,
    )
    provider = MockProvider(route=_route())

    summary = run_due_jobs(store, provider, now=lambda: NOW)

    assert summary.completed == 1
    assert provider.calls == []
    assert store.get_job(job.job_id).status == "completed"


def test_worker_cli_exits_successfully_when_there_are_no_due_jobs(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        worker_module, "load_settings", lambda: SimpleNamespace(tomtom_api_key=None)
    )

    exit_code = worker_module.main(["--database", str(tmp_path / "empty.sqlite3")])

    assert exit_code == 0
    assert capsys.readouterr().out.strip() == (
        "LifePilot worker pass: claimed=0 succeeded=0 failed=0 completed=0 "
        "notifications_submitted=0 notification_failures=0"
    )


def test_worker_cli_returns_fatal_exit_code_with_sanitized_output(
    tmp_path, monkeypatch, capsys
):
    class BrokenStore:
        def __init__(self, database_path):
            raise RuntimeError(
                "failed https://api.tomtom.com/?key=secret at 13.123456,80.123456"
            )

    monkeypatch.setattr(worker_module, "SQLiteMonitoringJobStore", BrokenStore)
    monkeypatch.setattr(
        worker_module, "load_settings", lambda: SimpleNamespace(tomtom_api_key=None)
    )

    exit_code = worker_module.main(["--database", str(tmp_path / "broken.sqlite3")])
    output = capsys.readouterr().out

    assert exit_code == 1
    assert output.strip() == "LifePilot worker failed: unexpected internal error."
    assert "secret" not in output
    assert "tomtom.com" not in output
    assert "13.123456" not in output
