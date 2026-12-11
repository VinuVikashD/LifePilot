"""Offline WhatsApp alert simulation using isolated SQLite state and fake delivery."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
from types import SimpleNamespace
from typing import Optional
import uuid

from lifepilot.config import load_settings
from lifepilot.future_travel import FutureTravelAssessment
from lifepilot.routing.base import RouteAlternative, RouteRecommendation
from lifepilot.routing.job_store import SQLiteMonitoringJobStore
from lifepilot.routing.monitoring import TrafficCheckResult
from lifepilot.routing.whatsapp import (
    WhatsAppAlert,
    WhatsAppSendResult,
    format_traffic_alert,
)
from lifepilot.routing.worker import _deliver_whatsapp_alert


_EXPECTED_TEMPLATE = "route_monitoring_update"
_RECIPIENT = "+919000000001"  # Isolated, synthetic test value; never reported.


class DryRunWhatsAppSender:
    """Capture template messages without holding credentials or calling Meta."""

    dry_run = True

    def __init__(
        self,
        *,
        template_name: str,
        template_language: str,
        template_has_body_parameter: bool,
    ) -> None:
        self.template_name = template_name
        self.template_language = template_language
        self.template_has_body_parameter = template_has_body_parameter
        # The worker's preflight check needs only configured/recipient attributes.
        # No token, phone-number ID, or real recipient is loaded by this sender.
        self.config = SimpleNamespace(is_configured=True, recipient_number=None)
        self.messages: list[dict] = []

    def send(self, recipient_number: str, message: str) -> WhatsAppSendResult:
        del recipient_number  # Never retain or report recipient data.
        self.messages.append({
            "template_name": self.template_name,
            "template_language": self.template_language,
            "body_parameter_count": 1 if self.template_has_body_parameter else 0,
            "message": message,
            "status": "DRY_RUN",
            "meta_called": False,
        })
        return WhatsAppSendResult(status="DRY_RUN")


def _route(duration: int = 40) -> RouteRecommendation:
    return RouteRecommendation(
        summary="Simulated route",
        estimated_duration_minutes=duration,
        distance_kilometers=18.0,
        provider_name="Dry-run fixture",
        resolved_origin="Synthetic origin",
        resolved_destination="Synthetic destination",
    )


def _traffic_result(
    *,
    previous_minutes: Optional[int] = None,
    latest_minutes: Optional[int] = None,
    alternative: Optional[RouteAlternative] = None,
) -> TrafficCheckResult:
    old = previous_minutes or 40
    new = latest_minutes or old
    duration_increase = (
        previous_minutes is not None
        and latest_minutes is not None
        and latest_minutes > previous_minutes
        and latest_minutes - previous_minutes >= 10
    )
    return TrafficCheckResult(
        status="replan" if duration_increase or alternative else "suitable",
        message="Simulated provider result.",
        checked_at=datetime(2030, 1, 1, 7, tzinfo=timezone.utc),
        previous_recommendation=_route(old),
        previous_duration_minutes=previous_minutes,
        latest_duration_minutes=latest_minutes,
        duration_change_minutes=(latest_minutes - previous_minutes)
        if previous_minutes is not None and latest_minutes is not None else None,
        duration_change_percent=(latest_minutes - previous_minutes) * 100 / previous_minutes
        if previous_minutes and latest_minutes is not None else None,
        duration_increase_significant=duration_increase,
        significant_duration_increase=duration_increase,
        recommended_alternative=alternative,
    )


def _assessment(departure_at: datetime) -> FutureTravelAssessment:
    appointment_at = datetime(2030, 1, 1, 9, tzinfo=timezone.utc)
    return FutureTravelAssessment(
        appointment_at=appointment_at,
        checked_at=datetime(2030, 1, 1, 7, tzinfo=timezone.utc),
        estimated_duration_minutes=40,
        recommended_departure_at=departure_at,
        safety_buffer_minutes=20,
        departure_is_feasible=True,
        weather_risk="low",
        weather_summary="No weather scenario is used in this traffic dry-run.",
        recommendation="Simulated departure estimate.",
    )


def _record_scenario(
    store: SQLiteMonitoringJobStore,
    sender: DryRunWhatsAppSender,
    *,
    scenario: str,
    job_id: str,
    alert: Optional[WhatsAppAlert],
    now: datetime,
) -> dict:
    before = len(sender.messages)
    job = SimpleNamespace(job_id=job_id, job_kind="future_appointment")
    _deliver_whatsapp_alert(
        store,
        job,
        alert,
        sender=sender,
        now=now,
        cooldown_minutes=60,
    )
    intended = sender.messages[before] if len(sender.messages) > before else None
    return {
        "scenario": scenario,
        "alert_generated": alert is not None,
        "message": alert.message if alert is not None else None,
        "delivery_status": "DRY_RUN" if intended else "NOT_SENT",
        "meta_called": False,
        "consent_respected": alert is None or intended is not None,
    }


def run_whatsapp_notification_dry_run(
    database_path: str | Path,
    *,
    template_name: str,
    template_language: str,
    template_has_body_parameter: bool,
) -> dict:
    """Exercise existing alert formatting, consent, cooldown and dedupe offline.

    ``database_path`` must point to an isolated temporary/test database. The CLI
    below always creates one in a temporary directory and never uses app storage.
    """
    if template_name != _EXPECTED_TEMPLATE:
        raise ValueError("Dry-run requires the configured route_monitoring_update template.")
    if not template_language:
        raise ValueError("A template language must be configured for dry-run verification.")
    if template_has_body_parameter is not True:
        raise ValueError(
            "route_monitoring_update must be configured with exactly one text body parameter."
        )

    store = SQLiteMonitoringJobStore(database_path)
    now = datetime(2030, 1, 1, 7, tzinfo=timezone.utc)
    store.save_whatsapp_preferences(
        recipient_number=_RECIPIENT,
        enabled=True,
        consent_confirmed=True,
        recipient_verified=True,
        weather_enabled=True,
        traffic_enabled=True,
        appointments_enabled=True,
        cooldown_minutes=60,
        now=now,
    )
    sender = DryRunWhatsAppSender(
        template_name=template_name,
        template_language=template_language,
        template_has_body_parameter=template_has_body_parameter,
    )

    duration_alert = format_traffic_alert(
        _traffic_result(previous_minutes=40, latest_minutes=55)
    )
    alternative_alert = format_traffic_alert(
        _traffic_result(
            alternative=RouteAlternative(
                label="Alternative 1",
                estimated_duration_minutes=32,
                distance_kilometers=17.4,
            )
        )
    )
    departure_alert = format_traffic_alert(
        _traffic_result(),
        previous=_assessment(datetime(2030, 1, 1, 8, 0, tzinfo=timezone.utc)),
        current=_assessment(datetime(2030, 1, 1, 7, 40, tzinfo=timezone.utc)),
        departure_change_threshold_minutes=10,
    )
    insignificant_alert = format_traffic_alert(
        _traffic_result(previous_minutes=40, latest_minutes=43)
    )

    scenario_alerts = [
        ("significant_duration_increase", duration_alert),
        ("meaningfully_faster_alternative", alternative_alert),
        ("material_departure_change", departure_alert),
        ("insignificant_duration_change", insignificant_alert),
    ]
    scenarios = [
        _record_scenario(
            store, sender, scenario=name, job_id="dryrun-" + name,
            alert=alert, now=now,
        )
        for name, alert in scenario_alerts
    ]

    # Same event is suppressed; a new event inside the saved 60-minute cooldown
    # is also suppressed, while a changed event after cooldown is permitted.
    policy_job = SimpleNamespace(job_id="dryrun-policy", job_kind="route")
    policy_alert = duration_alert
    before_policy = len(sender.messages)
    _deliver_whatsapp_alert(
        store, policy_job, policy_alert, sender=sender,
        now=now, cooldown_minutes=60,
    )
    duplicate_before = len(sender.messages)
    _deliver_whatsapp_alert(
        store, policy_job, policy_alert, sender=sender,
        now=now + timedelta(minutes=1), cooldown_minutes=60,
    )
    duplicate_suppressed = len(sender.messages) == duplicate_before
    changed_alert = format_traffic_alert(
        _traffic_result(previous_minutes=40, latest_minutes=60)
    )
    _deliver_whatsapp_alert(
        store, policy_job, changed_alert, sender=sender,
        now=now + timedelta(minutes=30), cooldown_minutes=60,
    )
    cooldown_suppressed = len(sender.messages) == duplicate_before
    _deliver_whatsapp_alert(
        store, policy_job, changed_alert, sender=sender,
        now=now + timedelta(minutes=61), cooldown_minutes=60,
    )
    cooldown_allows_after_expiry = len(sender.messages) == duplicate_before + 1

    # Exercise global consent and the traffic category preference separately.
    store.save_whatsapp_preferences(
        recipient_number=_RECIPIENT,
        enabled=False,
        consent_confirmed=False,
        recipient_verified=False,
        weather_enabled=True,
        traffic_enabled=True,
        appointments_enabled=True,
        cooldown_minutes=60,
        now=now + timedelta(minutes=62),
    )
    before_consent = len(sender.messages)
    _deliver_whatsapp_alert(
        store, SimpleNamespace(job_id="dryrun-no-consent", job_kind="route"),
        policy_alert, sender=sender, now=now + timedelta(minutes=62), cooldown_minutes=60,
    )
    consent_blocks = len(sender.messages) == before_consent

    store.save_whatsapp_preferences(
        recipient_number=_RECIPIENT,
        enabled=True,
        consent_confirmed=True,
        recipient_verified=True,
        weather_enabled=True,
        traffic_enabled=False,
        appointments_enabled=True,
        cooldown_minutes=60,
        now=now + timedelta(minutes=63),
    )
    before_preference = len(sender.messages)
    _deliver_whatsapp_alert(
        store, SimpleNamespace(job_id="dryrun-traffic-disabled", job_kind="route"),
        policy_alert, sender=sender, now=now + timedelta(minutes=63), cooldown_minutes=60,
    )
    traffic_preference_blocks = len(sender.messages) == before_preference

    return {
        "mode": "DRY_RUN",
        "meta_called": False,
        "tomtom_called": False,
        "open_meteo_called": False,
        "database_isolated": True,
        "template": {
            "name": template_name,
            "language": template_language,
            "body_parameter_count": 1,
        },
        "scenarios": scenarios,
        "policy_checks": {
            "duplicate_alert_suppressed": duplicate_suppressed,
            "different_alert_suppressed_within_60_minutes": cooldown_suppressed,
            "different_alert_allowed_after_60_minutes": cooldown_allows_after_expiry,
            "global_consent_blocks_alert": consent_blocks,
            "disabled_traffic_preference_blocks_alert": traffic_preference_blocks,
        },
        "captured_messages": sender.messages,
    }


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run offline LifePilot WhatsApp alert scenarios. No APIs are called."
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Write the safe JSON report here (must not already exist).",
    )
    args = parser.parse_args(argv)
    settings = load_settings()
    try:
        with tempfile.TemporaryDirectory(prefix="lifepilot-wa-dryrun-") as temp_dir:
            report = run_whatsapp_notification_dry_run(
                Path(temp_dir) / "isolated-monitoring.sqlite3",
                template_name=settings.whatsapp_alert_template_name or "",
                template_language=settings.whatsapp_template_language,
                template_has_body_parameter=settings.whatsapp_template_has_body_parameter,
            )
    except ValueError as exc:
        parser.error(str(exc))

    output_path = args.output or (
        Path(tempfile.gettempdir()) / f"lifepilot-whatsapp-dry-run-{uuid.uuid4().hex[:12]}.json"
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"Safe dry-run report saved to: {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
