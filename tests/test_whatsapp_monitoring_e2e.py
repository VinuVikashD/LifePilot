"""Worker-level WhatsApp route alert integration tests using isolated SQLite and mocks."""

from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace

import pytest

from lifepilot.routing.base import GeocodedLocation, RouteAlternative, RouteRecommendation
from lifepilot.routing.job_store import SQLiteMonitoringJobStore
from lifepilot.routing.monitoring import TrafficMonitoringThresholds
from lifepilot.routing.tomtom import TomTomTimeoutError
from lifepilot.routing.whatsapp import WhatsAppDeliveryError
from lifepilot.routing.worker import run_due_jobs
from lifepilot.travel import TravelRouteRequest


NOW = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)
ORIGIN = GeocodedLocation(
    formatted_address="Mocked origin", latitude=13.01, longitude=80.21,
    user_confirmed=True,
)
DESTINATION = GeocodedLocation(
    formatted_address="Mocked destination", latitude=13.08, longitude=80.27,
    user_confirmed=True,
)


def _route(minutes, alternatives=()):
    return RouteRecommendation(
        summary="Mock route estimate",
        estimated_duration_minutes=minutes,
        distance_kilometers=20.0,
        provider_name="Mock TomTom response",
        resolved_origin=ORIGIN.display_label,
        resolved_destination=DESTINATION.display_label,
        alternatives=list(alternatives),
    )


def _request():
    return TravelRouteRequest(
        origin="Mock origin",
        destination="Mock destination",
        requested_date=(NOW + timedelta(days=1)).date(),
        requested_time=time(12, 0),
        time_kind="departure",
        transport_mode="driving",
    )


def _setup(tmp_path, *, baseline=60, enabled=True, consent=True, traffic=True, cooldown=60):
    store = SQLiteMonitoringJobStore(tmp_path / "isolated-monitoring.sqlite3")
    job = store.create_job(
        opted_in=True,
        origin_confirmed=True,
        destination_confirmed=True,
        request=_request(),
        origin=ORIGIN,
        destination=DESTINATION,
        thresholds=TrafficMonitoringThresholds(),
        initial_recommendation=_route(baseline),
        now=NOW,
        next_check_at=NOW,
        check_interval_seconds=300,
    )
    store.save_whatsapp_preferences(
        recipient_number="+919876543210",
        enabled=enabled,
        consent_confirmed=consent,
        recipient_verified=True,
        weather_enabled=False,
        traffic_enabled=traffic,
        appointments_enabled=False,
        cooldown_minutes=cooldown,
        now=NOW,
    )
    return store, job


class MockTomTomProvider:
    def __init__(self, route=None, error=None):
        self.route = route
        self.error = error
        self.calls = []

    def get_route(self, request, *, origin=None, destination=None):
        self.calls.append((request, origin, destination))
        if self.error:
            raise self.error
        return self.route


class MockWhatsAppSender:
    config = SimpleNamespace(is_configured=True, recipient_number=None)

    def __init__(self, *, error=None):
        self.error = error
        self.calls = []

    def send(self, recipient, message):
        self.calls.append((recipient, message))
        if self.error:
            raise self.error
        return SimpleNamespace(
            status="SENT", provider_message_id="wamid.mocked", provider_status_code=200
        )


def _run(store, route, sender, checked_at=NOW, error=None):
    provider = MockTomTomProvider(route=route, error=error)
    summary = run_due_jobs(
        store,
        provider,
        now=lambda: checked_at,
        whatsapp_sender=sender,
        whatsapp_alert_cooldown_minutes=60,
    )
    return summary, provider


def test_significant_traffic_increase_sends_and_persists_success(tmp_path):
    store, job = _setup(tmp_path)
    sender = MockWhatsAppSender()
    summary, provider = _run(store, _route(80), sender)

    assert provider.calls == [(_request(), ORIGIN, DESTINATION)]
    assert summary.succeeded == 1 and summary.failed == 0
    assert summary.notifications_submitted == 1
    assert len(sender.calls) == 1
    assert "80 minutes, up from 60 minutes" in sender.calls[0][1]
    latest = store.latest_whatsapp_notification(job.job_id)
    assert latest["status"] == "SENT"
    assert latest["provider_status_code"] == 200


def test_faster_alternative_triggers_alert_even_when_primary_duration_is_unchanged(tmp_path):
    store, job = _setup(tmp_path)
    alternative = RouteAlternative(
        label="Alternative 1", estimated_duration_minutes=52, distance_kilometers=18.0
    )
    sender = MockWhatsAppSender()
    summary, _ = _run(store, _route(60, [alternative]), sender)

    assert summary.notifications_submitted == 1
    assert len(sender.calls) == 1
    assert "Alternative 1" in sender.calls[0][1]
    assert store.latest_whatsapp_notification(job.job_id)["status"] == "SENT"


def test_insignificant_route_change_does_not_send_or_record_alert(tmp_path):
    store, job = _setup(tmp_path)
    sender = MockWhatsAppSender()
    summary, _ = _run(store, _route(65), sender)

    assert summary.succeeded == 1
    assert summary.notifications_submitted == 0
    assert sender.calls == []
    assert store.latest_whatsapp_notification(job.job_id) is None


def test_duplicate_condition_after_recovery_is_suppressed_by_cooldown(tmp_path):
    store, job = _setup(tmp_path)
    sender = MockWhatsAppSender()
    first, _ = _run(store, _route(80), sender, NOW)
    recovery, _ = _run(store, _route(60), sender, NOW + timedelta(minutes=5))
    repeated, _ = _run(store, _route(80), sender, NOW + timedelta(minutes=10))

    assert first.notifications_submitted == 1
    assert recovery.succeeded == 1
    assert repeated.succeeded == 1 and repeated.notifications_submitted == 0
    assert len(sender.calls) == 1
    assert store.latest_whatsapp_notification(job.job_id)["status"] == "SENT"


def test_cooldown_suppresses_a_changed_significant_condition(tmp_path):
    store, job = _setup(tmp_path)
    sender = MockWhatsAppSender()
    first, _ = _run(store, _route(80), sender, NOW)
    second, _ = _run(store, _route(110), sender, NOW + timedelta(minutes=5))

    assert first.notifications_submitted == 1
    assert second.succeeded == 1 and second.notifications_submitted == 0
    assert len(sender.calls) == 1


@pytest.mark.parametrize(
    "enabled,consent,traffic",
    [(False, False, True), (False, True, True), (True, True, False)],
)
def test_missing_consent_or_disabled_preferences_block_sending(
    tmp_path, enabled, consent, traffic
):
    store, job = _setup(
        tmp_path, enabled=enabled, consent=consent, traffic=traffic
    )
    sender = MockWhatsAppSender()
    summary, _ = _run(store, _route(80), sender)

    assert summary.succeeded == 1
    assert summary.notifications_submitted == 0
    assert sender.calls == []
    latest = store.latest_whatsapp_notification(job.job_id)
    assert latest["status"] == "DISABLED"
    assert latest["error_category"] == "user_opt_in_disabled"


def test_tomtom_failure_preserves_route_and_does_not_create_alert(tmp_path):
    store, job = _setup(tmp_path)
    sender = MockWhatsAppSender()
    summary, provider = _run(
        store, None, sender, error=TomTomTimeoutError("mock timeout")
    )

    persisted = store.get_job(job.job_id)
    assert len(provider.calls) == 1
    assert summary.failed == 1 and summary.notifications_submitted == 0
    assert persisted.last_successful_route == _route(60)
    assert sender.calls == []
    assert store.latest_whatsapp_notification(job.job_id) is None


def test_whatsapp_failure_keeps_successful_route_and_persists_failure(tmp_path):
    store, job = _setup(tmp_path)
    sender = MockWhatsAppSender(
        error=WhatsAppDeliveryError("rate_limited", 429)
    )
    summary, _ = _run(store, _route(80), sender)

    assert summary.succeeded == 1
    assert summary.notification_failures == 1
    assert store.get_job(job.job_id).last_successful_route == _route(80)
    latest = store.latest_whatsapp_notification(job.job_id)
    assert latest["status"] == "FAILED"
    assert latest["error_category"] == "rate_limited"
    assert latest["provider_status_code"] == 429


def test_sanitized_meta_diagnostics_persist_after_worker_send_failure(tmp_path):
    store, job = _setup(tmp_path)
    sender = MockWhatsAppSender(
        error=WhatsAppDeliveryError(
            "authentication_failed",
            401,
            provider_error_code=190,
            provider_error_subcode=463,
            provider_error_type="OAuthException",
            safe_detail="Session expired; token [redacted]; number [redacted]",
        )
    )
    summary, _ = _run(store, _route(80), sender)

    latest = store.latest_whatsapp_notification(job.job_id)
    assert summary.notification_failures == 1
    assert latest["status"] == "FAILED"
    assert latest["provider_status_code"] == 401
    assert latest["provider_error_code"] == 190
    assert latest["provider_error_subcode"] == 463
    assert latest["provider_error_type"] == "OAuthException"
    assert latest["provider_error_detail"] == (
        "Session expired; token [redacted]; number [redacted]"
    )
    raw_db = (tmp_path / "isolated-monitoring.sqlite3").read_bytes()
    assert b"Authorization" not in raw_db
    assert b"mock-secret" not in raw_db
